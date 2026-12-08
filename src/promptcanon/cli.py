import asyncio
from importlib.metadata import version as installed_version
from pathlib import Path
from typing import Annotated

import typer
from httpx import AsyncClient

from promptcanon.baseline.diff import compare_baselines, evaluate_gate
from promptcanon.baseline.store import load_baseline
from promptcanon.config import ConfigError, load_config
from promptcanon.models import Baseline, GateConfig
from promptcanon.report import OutputFormat, render_results
from promptcanon.runner.evaluation import CaseResult, evaluate

app = typer.Typer(
    help="Prompt 和 Agent 的行为回归测试。",
    no_args_is_help=True,
    add_completion=False,
)


@app.callback(invoke_without_command=True)
def cli(
    version: Annotated[bool, typer.Option("--version", help="显示已安装的版本号。")] = False,
) -> None:
    if version:
        typer.echo(f"promptcanon {installed_version('promptcanon')}")
        raise typer.Exit()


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
) -> None:
    """运行端点评测，比较基线并检查门禁阈值。"""
    try:
        settings = load_config(config)
        baseline = load_baseline(config.parent / settings.baseline) if settings.baseline else None
        if concurrency is not None:
            defaults = settings.defaults.model_copy(update={"concurrency": concurrency})
            settings = settings.model_copy(update={"defaults": defaults})
        results = asyncio.run(_evaluate_run(settings, endpoint, tag))
        gate = evaluate_gate(settings, results, baseline, endpoint_name=endpoint, tag=tag)
    except ConfigError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(2) from None

    typer.echo(render_results(results, output_format, gate=gate))
    if gate.exit_code:
        raise typer.Exit(gate.exit_code)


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
    config: GateConfig, endpoint: str | None, tag: str | None
) -> list[CaseResult]:
    async with AsyncClient() as client:
        return await evaluate(client, config, endpoint_name=endpoint, tag=tag)


def main() -> None:
    app()
