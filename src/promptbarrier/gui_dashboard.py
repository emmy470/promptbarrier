"""Small, dependency-free dashboard data for the desktop application."""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass

from promptbarrier.baseline.diff import EndpointMetrics, GateResult
from promptbarrier.gui_theme import (
    GATE_STATUS_COLORS as GATE_STATUS_COLORS,
)
from promptbarrier.gui_theme import (
    NOT_RUN_COLOR as NOT_RUN_COLOR,
)
from promptbarrier.gui_theme import (
    STATUS_COLORS as STATUS_COLORS,
)
from promptbarrier.runner.evaluation import CaseResult

STATUS_ORDER = ("pass", "flaky", "fail", "error")
STATUS_LABELS = {
    "pass": "通过",
    "flaky": "不稳定",
    "fail": "失败",
    "error": "错误",
}
STATUS_LABELS_EN = {
    "pass": "Pass",
    "flaky": "Flaky",
    "fail": "Fail",
    "error": "Error",
}
GATE_STATUS_LABELS = {
    0: "通过",
    1: "阻断",
    2: "配置错误",
    3: "执行错误",
}
GATE_STATUS_LABELS_EN = {
    0: "Passed",
    1: "Blocked",
    2: "Config error",
    3: "Execution error",
}
GATE_STATUS_DETAILS = {
    0: "门禁通过",
    1: "门禁阈值未通过",
    2: "评测配置错误",
    3: "评测执行失败",
}
GATE_STATUS_DETAILS_EN = {
    0: "Gate passed",
    1: "Gate thresholds failed",
    2: "Configuration error",
    3: "Execution failed",
}


def status_label(language: str, status: str) -> str:
    table = STATUS_LABELS_EN if language == "en" else STATUS_LABELS
    return table.get(status, status)


def gate_status_label(language: str, exit_code: int) -> str:
    table = GATE_STATUS_LABELS_EN if language == "en" else GATE_STATUS_LABELS
    unknown = f"Exit code {exit_code}" if language == "en" else f"退出码 {exit_code}"
    return table.get(exit_code, unknown)


def gate_status_detail(language: str, exit_code: int) -> str:
    table = GATE_STATUS_DETAILS_EN if language == "en" else GATE_STATUS_DETAILS
    unknown = f"Gate exit code {exit_code}" if language == "en" else f"门禁退出码 {exit_code}"
    return table.get(exit_code, unknown)


@dataclass(frozen=True)
class DashboardData:
    """Values rendered by the dashboard cards and status distribution bar."""

    gate_exit_code: int | None
    gate_label: str
    gate_detail: str
    gate_color: str
    total_cases: int
    status_counts: dict[str, int]
    total_assertions: int
    passed_assertions: int
    failed_assertions: int
    errored_assertions: int
    endpoint: str | None
    pass_rate: float | None
    pass_rate_delta: float | None
    p95_latency_ms: float | None
    p95_latency_delta_ms: float | None
    total_cost_usd: float | None
    total_cost_delta_usd: float | None
    total_cost_increase_pct: float | None
    baseline_available: bool
    cases_digest_changed: bool
    issue_counts: dict[str, int]


def build_dashboard(
    results: Sequence[CaseResult],
    gate: GateResult | None,
    endpoint_name: str | None = None,
    *,
    language: str = "zh",
) -> DashboardData:
    """Summarize results, selected endpoint metrics, and gate diagnostics."""

    counts: Counter[str] = Counter(result.status for result in results)
    status_counts = {status: counts.get(status, 0) for status in STATUS_ORDER}
    total_assertions = passed_assertions = failed_assertions = errored_assertions = 0
    for result in results:
        for sample in result.samples:
            for outcome in sample.assertion_results:
                total_assertions += 1
                if outcome.status == "pass":
                    passed_assertions += 1
                elif outcome.status == "fail":
                    failed_assertions += 1
                else:
                    errored_assertions += 1

    exit_code = gate.exit_code if gate is not None else None
    if exit_code is None:
        gate_label = "Not run" if language == "en" else "未运行"
        gate_detail = "No evaluation yet" if language == "en" else "尚未运行评测"
        gate_color = NOT_RUN_COLOR
    else:
        gate_label = gate_status_label(language, exit_code)
        gate_detail = gate_status_detail(language, exit_code)
        gate_color = GATE_STATUS_COLORS.get(exit_code, NOT_RUN_COLOR)

    endpoint: str | None = None
    metrics: EndpointMetrics | None = None
    pass_rate_delta = p95_delta = cost_delta = growth = None
    if gate is not None and gate.endpoints:
        endpoint = endpoint_name if endpoint_name in gate.endpoints else next(iter(gate.endpoints))
        metrics = gate.endpoints[endpoint]
        if gate.comparison is not None:
            diff = gate.comparison.endpoints.get(endpoint)
            if diff is not None:
                pass_rate_delta = diff.pass_rate_delta
                p95_delta = diff.p95_latency_delta_ms
                cost_delta = diff.total_cost_delta_usd
                growth = diff.total_cost_increase_pct

    issue_counts = {"fail": 0, "warn": 0}
    if gate is not None:
        for issue in gate.issues:
            issue_counts[issue.level] = issue_counts.get(issue.level, 0) + 1

    return DashboardData(
        gate_exit_code=exit_code,
        gate_label=gate_label,
        gate_detail=gate_detail,
        gate_color=gate_color,
        total_cases=len(results),
        status_counts=status_counts,
        total_assertions=total_assertions,
        passed_assertions=passed_assertions,
        failed_assertions=failed_assertions,
        errored_assertions=errored_assertions,
        endpoint=endpoint,
        pass_rate=metrics.pass_rate if metrics is not None else None,
        pass_rate_delta=pass_rate_delta,
        p95_latency_ms=metrics.p95_latency_ms if metrics is not None else None,
        p95_latency_delta_ms=p95_delta,
        total_cost_usd=metrics.total_cost_usd if metrics is not None else None,
        total_cost_delta_usd=cost_delta,
        total_cost_increase_pct=growth,
        baseline_available=gate is not None and gate.comparison is not None,
        cases_digest_changed=bool(
            gate is not None
            and gate.comparison is not None
            and gate.comparison.cases_digest_changed
        ),
        issue_counts=issue_counts,
    )


def format_percent(value: float | None) -> str:
    return "—" if value is None else f"{value:.2%}"


def format_percent_delta(value: float | None) -> str:
    return "—" if value is None else f"{value * 100:+.2f} 个百分点"


def format_latency(value: float | None) -> str:
    return "—" if value is None else f"{value:g} ms"


def format_latency_delta(value: float | None) -> str:
    return "—" if value is None else f"{value:+g} ms"


def format_cost(value: float | None, *, signed: bool = False) -> str:
    if value is None:
        return "未知"
    magnitude = f"{abs(value):.6f}".rstrip("0").rstrip(".") or "0"
    if signed:
        sign = "+" if value >= 0 else "-"
        return f"{sign}${magnitude}"
    sign = "-" if value < 0 else ""
    return f"{sign}${magnitude}"


def format_cost_delta(delta: float | None, increase_pct: float | None) -> str:
    if delta is None:
        return "—"
    text = format_cost(delta, signed=True)
    if increase_pct is not None:
        text += f"（{increase_pct:+g}%）"
    return text


def status_segments(
    counts: dict[str, int], *, language: str = "zh"
) -> tuple[tuple[str, str, int, str], ...]:
    table = STATUS_LABELS_EN if language == "en" else STATUS_LABELS
    return tuple(
        (status, table[status], counts.get(status, 0), STATUS_COLORS[status])
        for status in STATUS_ORDER
    )
