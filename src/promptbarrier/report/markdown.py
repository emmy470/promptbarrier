"""Render a Markdown report suitable for GitHub."""

from collections.abc import Iterable, Iterator, Sequence

from promptbarrier.baseline.diff import GateResult
from promptbarrier.report.common import count_line, endpoint_rows, is_sampled, single_line
from promptbarrier.runner.evaluation import CaseResult

# Keep dynamic values as text inside table cells.
_CELL_ESCAPE = str.maketrans({char: f"&#{ord(char)};" for char in "\\`*_[]<>|&~@#.:!"})


def render_markdown(
    results: Sequence[CaseResult], summary: dict[str, int], gate: GateResult | None
) -> str:
    lines = ["## promptbarrier 评测报告", "", count_line(summary).replace(" | ", " · ")]
    if gate is not None:
        lines.extend(("", f"门禁退出码 `{gate.exit_code}`"))
        if gate.endpoints:
            lines.extend(("", "### 端点汇总", ""))
            lines.extend(
                _table(
                    ("端点", "加权通过率", "P95 延迟", "估算总费用"),
                    (
                        (_cell(name), rate, latency, cost)
                        for name, rate, latency, cost in endpoint_rows(gate)
                    ),
                )
            )
    lines.extend(("", "### 用例结果", ""))
    if is_sampled(results):
        lines.extend(
            _table(
                ("端点", "用例", "状态", "通过样本", "耗时（ms，均值）", "说明"),
                (
                    (
                        _cell(result.execution.endpoint_name),
                        _cell(result.execution.case_id),
                        result.status.upper(),
                        f"{result.passed_samples}/{result.total_samples}",
                        f"{result.latency_ms:g}",
                        _cell(result.reason or "—"),
                    )
                    for result in results
                ),
            )
        )
    else:
        lines.extend(
            _table(
                ("端点", "用例", "状态", "耗时（ms）", "说明"),
                (
                    (
                        _cell(result.execution.endpoint_name),
                        _cell(result.execution.case_id),
                        result.status.upper(),
                        f"{result.execution.latency_ms:g}",
                        _cell(result.reason or "—"),
                    )
                    for result in results
                ),
            )
        )
    if gate is not None and gate.issues:
        lines.extend(("", "### 门禁诊断", ""))
        lines.extend(
            _table(
                ("级别", "规则", "端点", "用例", "说明"),
                (
                    (
                        issue.level.upper(),
                        _cell(issue.rule),
                        _cell(issue.endpoint or "—"),
                        _cell(issue.case_id or "—"),
                        _cell(issue.message),
                    )
                    for issue in gate.issues
                ),
            )
        )
    return "\n".join(lines)


def _table(headings: tuple[str, ...], rows: Iterable[tuple[str, ...]]) -> Iterator[str]:
    yield f"| {' | '.join(headings)} |"
    yield f"| {' | '.join(['---'] * len(headings))} |"
    for row in rows:
        yield f"| {' | '.join(row)} |"


def _cell(value: str) -> str:
    return single_line(value).translate(_CELL_ESCAPE)
