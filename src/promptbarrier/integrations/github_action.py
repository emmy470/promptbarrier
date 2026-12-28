"""Create the GitHub Actions report before the composite step enforces the gate."""

import asyncio
import json
import os
from pathlib import Path
from tempfile import mkdtemp

from httpx import AsyncClient

from promptbarrier.baseline.diff import GateIssue, GateResult, evaluate_gate
from promptbarrier.baseline.store import baseline_path, load_baseline
from promptbarrier.config import ConfigError, load_config
from promptbarrier.report import OutputFormat, render_results
from promptbarrier.runner.evaluation import CaseResult, evaluate

_SUMMARY_LIMIT = 60_000


def main() -> None:
    results, gate = asyncio.run(
        _run(
            Path(os.environ["PROMPTBARRIER_CONFIG"]),
            os.environ["PROMPTBARRIER_ENDPOINTS"],
            os.environ["PROMPTBARRIER_REQUIRE_BASELINE"],
        )
    )
    target = Path(mkdtemp(prefix="promptbarrier-", dir=os.environ["RUNNER_TEMP"]))
    report_path = target / "report.md"
    report = render_results(results, OutputFormat.MARKDOWN, gate=gate) + "\n"
    report_path.write_text(report, encoding="utf-8", newline="\n")
    for fmt in (OutputFormat.JSON, OutputFormat.HTML):
        content = render_results(results, fmt, gate=gate) + "\n"
        (target / f"report.{fmt}").write_text(content, encoding="utf-8", newline="\n")

    summary = _summary(report)
    summary_path = report_path
    if summary != report:
        summary_path = target / "summary.md"
        summary_path.write_text(summary, encoding="utf-8", newline="\n")

    with Path(os.environ["GITHUB_STEP_SUMMARY"]).open("a", encoding="utf-8", newline="\n") as file:
        file.write(summary)
    with Path(os.environ["GITHUB_OUTPUT"]).open("a", encoding="utf-8", newline="\n") as file:
        file.write(
            f"exit-code={gate.exit_code}\nreport-path={report_path}\nsummary-path={summary_path}\n"
            f"json-path={target / 'report.json'}\nhtml-path={target / 'report.html'}\n"
        )


async def _run(
    config_path: Path, endpoints: str, require_baseline: str
) -> tuple[list[CaseResult], GateResult]:
    try:
        names = _parse_endpoints(endpoints)
        required = require_baseline.lower()
        if required not in {"true", "false"}:
            raise ConfigError("require_baseline 须为 true 或 false")
        config = load_config(config_path)
        source = baseline_path(config_path, config)
        baseline = load_baseline(source)
        if required == "true" and baseline is None:
            raise ConfigError(f"基线文件 {source} 不存在，请先执行 baseline update")
        async with AsyncClient() as client:
            results = await evaluate(client, config, endpoint_names=names)
        gate = evaluate_gate(config, results, baseline, endpoint_names=names)
    except ConfigError as exc:
        results = []
        gate = GateResult(exit_code=2, issues=[GateIssue(rule="configuration", message=str(exc))])
    return results, gate


def _parse_endpoints(value: str) -> tuple[str, ...] | None:
    if not value.strip():
        return None
    message = "endpoints 须为包含端点名称的非空 JSON 字符串数组"
    try:
        names = json.loads(value)
    except (ValueError, RecursionError):
        raise ConfigError(message) from None
    if (
        not isinstance(names, list)
        or not names
        or any(not isinstance(name, str) or not name.strip() for name in names)
    ):
        raise ConfigError(message)
    if len(set(names)) != len(names):
        raise ConfigError("endpoints 包含重复端点名称")
    return tuple(names)


def _summary(report: str) -> str:
    encoded = report.encode("utf-8")
    if len(encoded) <= _SUMMARY_LIMIT:
        return report
    note = "\n\n> 报告过长，此处显示前部内容。完整报告见 Action 的 `report-path` 输出。\n"
    limit = _SUMMARY_LIMIT - len(note.encode("utf-8"))
    head, _, _ = encoded[:limit].rpartition(b"\n")
    return head.decode("utf-8") + note


if __name__ == "__main__":
    main()
