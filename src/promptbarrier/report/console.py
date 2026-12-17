"""Render the terminal report with Rich status styles."""

from collections.abc import Sequence

from rich.console import Console
from rich.text import Text

from promptbarrier.baseline.diff import GateResult
from promptbarrier.report.common import count_line, gate_lines, single_line, summarize
from promptbarrier.runner.evaluation import CaseResult

_STATUS_STYLES = {
    "PASS": "green",
    "FLAKY": "bold yellow",
    "FAIL": "bold red",
    "ERROR": "bold magenta",
    "WARN": "yellow",
}


def render_console(
    results: Sequence[CaseResult], summary: dict[str, int], gate: GateResult | None
) -> Text:
    text = Text()
    for result in results:
        execution = result.execution
        status = result.status.upper()
        text.append(status, style=_STATUS_STYLES[status])
        text.append(f" {execution.endpoint_name!r} / {execution.case_id!r}")
        if result.total_samples > 1:
            text.append(f"（样本 {result.passed_samples}/{result.total_samples} 通过）")
        reason = result.reason
        if reason is not None:
            text.append(f" — {single_line(reason)}")
        text.append("\n")
    text.append(count_line(summary), style="bold")
    if gate is not None:
        for line in gate_lines(gate):
            text.append("\n")
            text.append(line, style=_STATUS_STYLES.get(line.partition(" ")[0], ""))
    return text


def print_console(
    results: Sequence[CaseResult], *, gate: GateResult | None = None, stderr: bool = False
) -> None:
    Console(stderr=stderr).print(render_console(results, summarize(results), gate), soft_wrap=True)
