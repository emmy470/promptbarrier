"""Counts and display values shared by the report formats."""

import re
from collections import Counter
from collections.abc import Iterable, Iterator, Sequence

from promptbarrier.baseline.diff import EndpointDiff, EndpointMetrics, GateIssue, GateResult
from promptbarrier.runner.evaluation import AssertionOutcome, CaseResult, SampleResult

_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f]")


def summarize(results: Sequence[CaseResult]) -> dict[str, int]:
    return status_counts((result.status for result in results), sampled=is_sampled(results))


def status_counts(statuses: Iterable[str], *, sampled: bool) -> dict[str, int]:
    counts = Counter(statuses)
    if sampled or counts["flaky"]:
        return {
            "pass": counts["pass"],
            "flaky": counts["flaky"],
            "fail": counts["fail"],
            "error": counts["error"],
        }
    return {status: counts[status] for status in ("pass", "fail", "error")}


def count_line(summary: dict[str, int]) -> str:
    if "flaky" in summary:
        return (
            f"通过 {summary['pass']} | 不稳定 {summary['flaky']} | "
            f"失败 {summary['fail']} | 错误 {summary['error']}"
        )
    return f"通过 {summary['pass']} | 失败 {summary['fail']} | 错误 {summary['error']}"


def is_sampled(results: Sequence[CaseResult]) -> bool:
    return any(result.total_samples > 1 for result in results)


def sampling_line(results: Sequence[CaseResult]) -> str:
    passed = sum(result.passed_samples for result in results)
    total = sum(result.total_samples for result in results)
    return f"样本通过 {passed}/{total}"


def assertion_label(outcome: AssertionOutcome) -> str:
    return f"断言 {outcome.number}（{outcome.type}）"


def assertion_line(outcome: AssertionOutcome) -> str:
    line = f"{assertion_label(outcome)} {outcome.status.upper()}"
    if outcome.error is not None:
        line += f"（{outcome.error.kind}）"
    if outcome.score is not None:
        line += f" 得分 {outcome.score:g}"
    if outcome.reason is not None and outcome.status != "pass":
        line += f" — {single_line(outcome.reason)}"
    return line


def has_multiple_assertions(results: Sequence[CaseResult]) -> bool:
    return any(len(sample.assertion_results) > 1 for result in results for sample in result.samples)


def assertion_counts(samples: Sequence[SampleResult]) -> tuple[int, int, int, int]:
    """Return total, passed, failed, and errored assertion outcomes."""
    outcomes = [outcome for sample in samples for outcome in sample.assertion_results]
    passed = sum(outcome.status == "pass" for outcome in outcomes)
    failed = sum(outcome.status == "fail" for outcome in outcomes)
    errored = sum(outcome.status == "error" for outcome in outcomes)
    return len(outcomes), passed, failed, errored


def single_line(text: str) -> str:
    return " ".join(_CONTROL.sub(" ", text).split())


def endpoint_rows(gate: GateResult) -> Iterator[tuple[str, str, str, str]]:
    differences = gate.comparison.endpoints if gate.comparison is not None else {}
    for name, metrics in gate.endpoints.items():
        yield (name, *_display_metrics(metrics, differences.get(name)))


def gate_lines(gate: GateResult) -> list[str]:
    lines = [
        f"{name!r} | 加权通过率 {rate} | P95 {latency} | 总费用 {cost}"
        for name, rate, latency, cost in endpoint_rows(gate)
    ]
    lines.extend(
        f"{issue.level.upper()} {issue_location(issue)} — {single_line(issue.message)}"
        for issue in gate.issues
    )
    lines.append(f"门禁退出码 {gate.exit_code}")
    return lines


def issue_location(issue: GateIssue) -> str:
    fields = [single_line(issue.rule)]
    fields.extend(repr(value) for value in (issue.endpoint, issue.case_id) if value is not None)
    return " / ".join(fields)


def _display_metrics(current: EndpointMetrics, diff: EndpointDiff | None) -> tuple[str, str, str]:
    rate = f"{current.pass_rate:.2%}"
    latency = f"{current.p95_latency_ms:g} ms"
    cost = f"${_usd(current.total_cost_usd)}" if current.total_cost_usd is not None else "未知"
    if diff is None or diff.baseline is None:
        return rate, latency, cost

    if diff.pass_rate_delta is not None:
        rate += (
            f"（基线 {diff.baseline.pass_rate:.2%}，{diff.pass_rate_delta * 100:+.2f} 个百分点）"
        )
    if diff.p95_latency_delta_ms is not None:
        latency += (
            f"（基线 {diff.baseline.p95_latency_ms:g} ms，{diff.p95_latency_delta_ms:+g} ms）"
        )
    if diff.baseline.total_cost_usd is not None:
        details = [f"基线 ${_usd(diff.baseline.total_cost_usd)}"]
        if diff.total_cost_delta_usd is not None:
            details.append(f"{_usd(diff.total_cost_delta_usd, signed=True)} USD")
        if diff.total_cost_increase_pct is not None:
            details.append(f"{diff.total_cost_increase_pct:+g}%")
        cost += f"（{'，'.join(details)}）"
    return rate, latency, cost


def _usd(value: float, *, signed: bool = False) -> str:
    formatted = f"{value:+.6f}" if signed else f"{value:.6f}"
    return formatted.rstrip("0").rstrip(".")
