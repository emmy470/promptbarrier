"""Render a Markdown report suitable for GitHub."""

from collections.abc import Iterable, Iterator, Sequence

from promptbarrier.baseline.diff import GateResult
from promptbarrier.report.common import (
    count_line,
    endpoint_rows,
    has_multiple_assertions,
    is_sampled,
    single_line,
)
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
    if has_multiple_assertions(results):
        sampled = is_sampled(results)
        headings = (
            ("端点", "用例", "样本", "断言", "类型", "状态", "得分", "说明")
            if sampled
            else ("端点", "用例", "断言", "类型", "状态", "得分", "说明")
        )
        lines.extend(("", "### 逐断言结果", ""))
        lines.extend(_table(headings, _assertion_rows(results, sampled=sampled)))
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


def _assertion_rows(results: Sequence[CaseResult], *, sampled: bool) -> Iterator[tuple[str, ...]]:
    for result in results:
        for sample_index, sample in enumerate(result.samples, start=1):
            prefix = [_cell(result.execution.endpoint_name), _cell(result.execution.case_id)]
            if sampled:
                prefix.append(f"{sample_index}/{result.total_samples}")
            if sample.assertion_results:
                for outcome in sample.assertion_results:
                    status = outcome.status.upper()
                    if outcome.error is not None:
                        status += f"（{outcome.error.kind}）"
                    score = f"{outcome.score:g}" if outcome.score is not None else "—"
                    yield (
                        *prefix,
                        str(outcome.number),
                        _cell(outcome.type),
                        _cell(status),
                        score,
                        _cell(outcome.reason or "—"),
                    )
                continue
            yield (
                *prefix,
                "—",
                "—",
                sample.status.upper(),
                "—",
                _cell(sample.reason or "未执行断言"),
            )


def _table(headings: tuple[str, ...], rows: Iterable[tuple[str, ...]]) -> Iterator[str]:
    yield f"| {' | '.join(headings)} |"
    yield f"| {' | '.join(['---'] * len(headings))} |"
    for row in rows:
        yield f"| {' | '.join(row)} |"


def _cell(value: str) -> str:
    return single_line(value).translate(_CELL_ESCAPE)
