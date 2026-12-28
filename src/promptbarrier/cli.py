import asyncio
from enum import StrEnum
from importlib.metadata import version as installed_version
from pathlib import Path
from typing import Annotated

import typer
from httpx import AsyncClient

from promptbarrier.baseline.diff import compare_baselines, evaluate_gate
from promptbarrier.baseline.store import (
    baseline_path,
    build_baseline,
    load_baseline,
    write_baseline,
)
from promptbarrier.config import ConfigError, load_config
from promptbarrier.demo import (
    DemoError,
    DemoFormat,
    render_demo_json,
    render_demo_text,
    run_demo,
)
from promptbarrier.files import write_new_text
from promptbarrier.models import Baseline, GateConfig
from promptbarrier.report import OutputFormat, render_results
from promptbarrier.report.console import print_console
from promptbarrier.report.html import render_html
from promptbarrier.report.markdown import render_markdown_reports
from promptbarrier.report.records import (
    LAST_REPORT,
    check_last_path,
    load_reports,
    save_last_report,
)
from promptbarrier.runner.evaluation import CaseResult, evaluate, evaluation_error_code
from promptbarrier.scaffold import init_config
from promptbarrier.validation import (
    ValidationFormat,
    render_validation_json,
    render_validation_text,
    validate_config,
)

app = typer.Typer(
    help="Prompt 和 Agent 的行为回归测试。",
    no_args_is_help=True,
    add_completion=False,
)
baseline_app = typer.Typer(help="管理评测基线。", no_args_is_help=True)
app.add_typer(baseline_app, name="baseline")


class ReportFormat(StrEnum):
    MD = "md"
    MARKDOWN = "markdown"
    HTML = "html"


@app.callback(invoke_without_command=True)
def cli(
    version: Annotated[bool, typer.Option("--version", help="显示已安装的版本号。")] = False,
) -> None:
    if version:
        typer.echo(f"promptbarrier {installed_version('promptbarrier')}")
        raise typer.Exit()


@app.command()
def init(
    prompt_dir: Annotated[
        Path, typer.Option("--prompt-dir", help="包含现有提示词文件的目录，递归扫描。")
    ] = Path("prompts"),
    output: Annotated[Path, typer.Option("--output", help="新建 YAML 骨架的路径。")] = Path(
        "gate.yaml"
    ),
    file_references: Annotated[
        bool,
        typer.Option(
            "--file-references",
            help="在生成的用例中引用提示词源文件，源文件改动会直接进入门禁。",
        ),
    ] = False,
) -> None:
    """扫描提示词目录、提取变量并生成回归用例骨架。"""
    try:
        count = init_config(prompt_dir, output, use_file_references=file_references)
    except ConfigError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(2) from None
    typer.echo(f"已生成 {output}，共 {count} 条用例。请填写模型、变量测试值和断言。")


@app.command()
def demo(
    output_format: Annotated[
        DemoFormat, typer.Option("--format", help="输出格式：text 或 json。")
    ] = DemoFormat.TEXT,
) -> None:
    """运行内置免密钥客服摘要演示，依次展示正常、阻断与恢复。"""
    try:
        result = run_demo()
    except DemoError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(1) from None
    if output_format is DemoFormat.JSON:
        typer.echo(render_demo_json(result).encode("utf-8"))
    else:
        typer.echo(render_demo_text(result), nl=False)


@app.command()
def validate(
    config: Annotated[Path, typer.Option("--config", help="YAML 用例配置文件。")] = Path(
        "gate.yaml"
    ),
    require_baseline: Annotated[
        bool,
        typer.Option("--require-baseline", help="缺少基线文件时按配置错误退出。"),
    ] = False,
    output_format: Annotated[
        ValidationFormat, typer.Option("--format", help="输出格式：text 或 json。")
    ] = ValidationFormat.TEXT,
) -> None:
    """离线检查配置、源文件、环境变量、基线与费用门槛。"""
    report = validate_config(config, require_baseline=require_baseline)
    if output_format is ValidationFormat.JSON:
        typer.echo(render_validation_json(report))
    else:
        typer.echo(render_validation_text(report))
    if report.exit_code:
        raise typer.Exit(report.exit_code)


@app.command()
def run(
    config: Annotated[Path, typer.Option("--config", help="YAML 用例配置文件。")] = Path(
        "gate.yaml"
    ),
    endpoint: Annotated[str | None, typer.Option("--endpoint", help="仅测试指定端点。")] = None,
    tag: Annotated[str | None, typer.Option("--tag", help="仅测试带指定标签的用例。")] = None,
    concurrency: Annotated[
        int | None, typer.Option("--concurrency", min=1, help="覆盖配置的并发上限。")
    ] = None,
    output_format: Annotated[
        OutputFormat, typer.Option("--format", help="输出结果格式。")
    ] = OutputFormat.TEXT,
    save_last: Annotated[
        bool, typer.Option("--save-last", help="保存 JSON 到当前目录的 .promptbarrier/last.json。")
    ] = False,
) -> None:
    """运行端点评测，比较基线并检查门禁阈值。"""
    try:
        settings = load_config(config)
        source = baseline_path(config, settings)
        baseline = load_baseline(source)
        if save_last:
            check_last_path(config, source)
        if concurrency is not None:
            defaults = settings.defaults.model_copy(update={"concurrency": concurrency})
            settings = settings.model_copy(update={"defaults": defaults})
        results = asyncio.run(_evaluate_run(settings, endpoint, tag))
        gate = evaluate_gate(settings, results, baseline, endpoint_name=endpoint, tag=tag)
    except ConfigError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(2) from None

    snapshot = None
    if output_format == OutputFormat.TEXT:
        print_console(results, gate=gate)
    else:
        report_text = render_results(results, output_format, gate=gate)
        if output_format == OutputFormat.JSON:
            snapshot = report_text
        typer.echo(
            report_text.encode("utf-8") if output_format == OutputFormat.HTML else report_text
        )
    if save_last:
        try:
            save_last_report(snapshot or render_results(results, OutputFormat.JSON, gate=gate))
        except ConfigError as exc:
            typer.echo(str(exc), err=True)
            raise typer.Exit(2) from None
    if gate.exit_code:
        raise typer.Exit(gate.exit_code)


@app.command()
def report(
    source: Annotated[
        Path | None, typer.Option("--input", help="读取评测或内置演示的 JSON 文件。")
    ] = None,
    last: Annotated[
        bool, typer.Option("--last", help="读取当前目录的 .promptbarrier/last.json（默认）。")
    ] = False,
    output_format: Annotated[
        ReportFormat, typer.Option("--format", help="输出 Markdown 或独立 HTML。")
    ] = ReportFormat.MD,
    output: Annotated[
        Path | None, typer.Option("--output", "-o", help="新建 UTF-8 报告文件，默认写入标准输出。")
    ] = None,
) -> None:
    """离线生成报告，保留原门禁结论。转换成功返回 0，输入或写入错误返回 2。"""
    try:
        if last and source is not None:
            raise ConfigError("--input 和 --last 只能指定一个")
        reports = load_reports(source or LAST_REPORT)
        text = (
            render_html(reports)
            if output_format == ReportFormat.HTML
            else render_markdown_reports(reports)
        )
        if output is None:
            typer.echo(text.encode("utf-8"))
        else:
            write_new_text(
                output, text + "\n", kind="报告", existence_hint="请用 --output 指定其他路径"
            )
    except ConfigError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(2) from None


@app.command()
def gui(
    config: Annotated[Path, typer.Option("--config", help="YAML 用例配置文件。")] = Path(
        "gate.yaml"
    ),
) -> None:
    """打开桌面图形界面，运行评测并查看断言与基线差异。"""
    from promptbarrier.desktop import main as desktop_main

    exit_code = desktop_main(["--config", str(config)])
    if exit_code:
        raise typer.Exit(exit_code)


@baseline_app.command("update")
def update_baseline(
    config: Annotated[Path, typer.Option("--config", help="YAML 用例配置文件。")] = Path(
        "gate.yaml"
    ),
    reason: Annotated[str | None, typer.Option("--reason", help="本次更新基线的原因。")] = None,
) -> None:
    """完整评测所有端点和用例并写入新基线。"""
    try:
        if reason is not None and not reason.strip():
            raise ConfigError("--reason 须包含非空白文本")
        settings = load_config(config)
        target = baseline_path(config, settings)
        load_baseline(target)
        results = asyncio.run(_evaluate_run(settings))
        error_code = evaluation_error_code(results)
        if error_code is not None:
            print_console(results, stderr=True)
            raise typer.Exit(error_code)
        write_baseline(target, build_baseline(settings, results, reason=reason))
    except ConfigError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(2) from None

    passed = sum(result.status == "pass" for result in results)
    failed = sum(result.status == "fail" for result in results)
    flaky = sum(result.status == "flaky" for result in results)
    typer.echo(f"已写入基线 {target}")
    if any(result.total_samples > 1 for result in results):
        total_samples = sum(result.total_samples for result in results)
        passed_samples = sum(result.passed_samples for result in results)
        typer.echo(
            f"评测 {len(results)} 项 | 样本 {passed_samples}/{total_samples} 通过 | "
            f"通过 {passed} | 不稳定 {flaky} | 失败 {failed}"
        )
    else:
        typer.echo(f"评测 {len(results)} 项 | 通过 {passed} | 失败 {failed}")


@app.command()
def compare(
    base: Annotated[Path, typer.Option("--base", help="作为参照的基线文件。")],
    head: Annotated[Path, typer.Option("--head", help="用于比较的基线文件。")],
) -> None:
    """离线对比两份基线并输出 JSON。"""
    try:
        difference = compare_baselines(_require_baseline(base), _require_baseline(head))
    except ConfigError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(2) from None
    typer.echo(difference.model_dump_json(indent=2))


def _require_baseline(path: Path) -> Baseline:
    baseline = load_baseline(path)
    if baseline is None:
        raise ConfigError(f"基线文件 {path} 不存在")
    return baseline


async def _evaluate_run(
    config: GateConfig, endpoint: str | None = None, tag: str | None = None
) -> list[CaseResult]:
    async with AsyncClient() as client:
        return await evaluate(client, config, endpoint_name=endpoint, tag=tag)


def main() -> None:
    app()
