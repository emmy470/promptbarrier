from __future__ import annotations

from typing import Literal

import pytest

from promptbarrier.assertions import AssertionResult
from promptbarrier.baseline.diff import (
    BaselineDiff,
    EndpointDiff,
    EndpointMetrics,
    GateIssue,
    GateResult,
)
from promptbarrier.gui_dashboard import (
    GATE_STATUS_COLORS,
    GATE_STATUS_DETAILS,
    GATE_STATUS_LABELS,
    NOT_RUN_COLOR,
    STATUS_COLORS,
    STATUS_LABELS,
    STATUS_ORDER,
    build_dashboard,
    format_cost,
    format_cost_delta,
    format_latency,
    format_latency_delta,
    format_percent,
    format_percent_delta,
    status_segments,
)
from promptbarrier.runner.evaluation import (
    AssertionOutcome,
    CaseResult,
    SampleResult,
)
from promptbarrier.runner.executor import ExecutionError, ExecutionResult
from promptbarrier.runner.providers import Completion


def sample_result(
    status: Literal["pass", "fail", "error"],
    *,
    outcomes: tuple[AssertionOutcome, ...] = (),
    sample: int = 0,
    latency_ms: float = 100.0,
) -> SampleResult:
    error = ExecutionError("http", "synthetic error") if status == "error" else None
    assertion = None if status == "error" else AssertionResult(status == "pass")
    return SampleResult(
        sample=sample,
        execution=ExecutionResult(
            "case",
            "candidate",
            1,
            latency_ms,
            Completion("raw reply", 10, 2),
            error,
        ),
        expect="pass",
        assertion=assertion,
        error=error,
        assertion_results=outcomes,
    )


def pass_case() -> CaseResult:
    outcomes = (
        AssertionOutcome(0, "exact", True),
        AssertionOutcome(1, "contains", True),
    )
    return CaseResult(
        sample_result("pass", outcomes=outcomes).execution,
        "pass",
        sample_results=(sample_result("pass", outcomes=outcomes),),
    )


def flaky_case() -> CaseResult:
    first = sample_result(
        "pass",
        outcomes=(AssertionOutcome(0, "exact", True),),
        sample=0,
        latency_ms=90,
    )
    second = sample_result(
        "fail",
        outcomes=(AssertionOutcome(0, "exact", False, reason="mismatch"),),
        sample=1,
        latency_ms=110,
    )
    return CaseResult(first.execution, "pass", sample_results=(first, second))


def fail_case() -> CaseResult:
    outcome = AssertionOutcome(0, "exact", False, reason="mismatch")
    return CaseResult(
        sample_result("fail", outcomes=(outcome,)).execution,
        "pass",
        sample_results=(sample_result("fail", outcomes=(outcome,)),),
    )


def error_case() -> CaseResult:
    outcome = AssertionOutcome(0, "exact", False, error=ExecutionError("config", "missing key"))
    return CaseResult(
        sample_result("error", outcomes=(outcome,)).execution,
        "pass",
        sample_results=(sample_result("error", outcomes=(outcome,)),),
    )


def comparison_gate() -> GateResult:
    baseline = EndpointMetrics(pass_rate=0.75, p95_latency_ms=180, total_cost_usd=0.008)
    current = EndpointMetrics(pass_rate=0.5, p95_latency_ms=200, total_cost_usd=0.01)
    diff = EndpointDiff(
        change="changed",
        baseline=baseline,
        current=current,
        pass_rate_delta=-0.25,
        p95_latency_delta_ms=20,
        total_cost_delta_usd=0.002,
        total_cost_increase_pct=25,
        cases={},
    )
    return GateResult(
        exit_code=1,
        endpoints={
            "candidate": current,
            "secondary": EndpointMetrics(pass_rate=1.0, p95_latency_ms=120, total_cost_usd=0.004),
        },
        comparison=BaselineDiff(cases_digest_changed=True, endpoints={"candidate": diff}),
        issues=[
            GateIssue(rule="min_pass_rate", level="fail", message="低于下限"),
            GateIssue(rule="cases_digest_changed", level="warn", message="指纹变化"),
        ],
    )


def test_build_dashboard_summarizes_results_metrics_and_issues() -> None:
    results = [pass_case(), flaky_case(), fail_case(), error_case()]
    gate = comparison_gate()

    data = build_dashboard(results, gate)

    assert data.gate_exit_code == 1
    assert data.gate_label == "阻断"
    assert data.gate_detail == "门禁阈值未通过"
    assert data.gate_color == GATE_STATUS_COLORS[1]
    assert data.total_cases == 4
    assert data.status_counts == {"pass": 1, "flaky": 1, "fail": 1, "error": 1}
    assert data.total_assertions == 6
    assert (data.passed_assertions, data.failed_assertions, data.errored_assertions) == (
        3,
        2,
        1,
    )
    assert data.endpoint == "candidate"
    assert data.pass_rate == 0.5
    assert data.pass_rate_delta == -0.25
    assert data.p95_latency_ms == 200
    assert data.p95_latency_delta_ms == 20
    assert data.total_cost_usd == 0.01
    assert data.total_cost_delta_usd == 0.002
    assert data.total_cost_increase_pct == 25
    assert data.baseline_available
    assert data.cases_digest_changed
    assert data.issue_counts == {"fail": 1, "warn": 1}


def test_build_dashboard_selects_requested_endpoint_and_handles_missing_values() -> None:
    gate = comparison_gate()
    secondary = build_dashboard([pass_case()], gate, endpoint_name="secondary")

    assert secondary.endpoint == "secondary"
    assert secondary.pass_rate == 1.0
    assert secondary.pass_rate_delta is None
    assert secondary.p95_latency_delta_ms is None
    assert secondary.total_cost_delta_usd is None
    assert secondary.baseline_available
    assert secondary.cases_digest_changed

    missing = build_dashboard([pass_case()], gate, endpoint_name="missing")
    assert missing.endpoint == "candidate"

    not_run = build_dashboard([pass_case()], None)
    assert not_run.gate_exit_code is None
    assert not_run.gate_label == "未运行"
    assert not_run.gate_detail == "尚未运行评测"
    assert not_run.gate_color == NOT_RUN_COLOR
    assert not_run.endpoint is None
    assert not_run.pass_rate is None
    assert not_run.baseline_available is False
    assert not_run.issue_counts == {"fail": 0, "warn": 0}


@pytest.mark.parametrize("exit_code", [0, 1, 2, 3, 99])
def test_gate_status_labels_cover_known_and_unknown_exit_codes(exit_code: int) -> None:
    data = build_dashboard([], GateResult.model_construct(exit_code=exit_code))

    assert data.gate_label == GATE_STATUS_LABELS.get(exit_code, f"退出码 {exit_code}")
    assert data.gate_detail == GATE_STATUS_DETAILS.get(exit_code, f"门禁退出码 {exit_code}")
    assert data.gate_color == GATE_STATUS_COLORS.get(exit_code, NOT_RUN_COLOR)


def test_formatters_and_status_segments() -> None:
    assert format_percent(None) == "—"
    assert format_percent(0.1234) == "12.34%"
    assert format_percent_delta(None) == "—"
    assert format_percent_delta(0.0123) == "+1.23 个百分点"
    assert format_percent_delta(-0.0123) == "-1.23 个百分点"
    assert format_latency(None) == "—"
    assert format_latency(100.0) == "100 ms"
    assert format_latency(123.45) == "123.45 ms"
    assert format_latency_delta(None) == "—"
    assert format_latency_delta(12.5) == "+12.5 ms"
    assert format_latency_delta(-5) == "-5 ms"
    assert format_cost(None) == "未知"
    assert format_cost(0) == "$0"
    assert format_cost(0.00072) == "$0.00072"
    assert format_cost(-0.00072) == "-$0.00072"
    assert format_cost(0.01, signed=True) == "+$0.01"
    assert format_cost(0, signed=True) == "+$0"
    assert format_cost(-0.01, signed=True) == "-$0.01"
    assert format_cost_delta(None, None) == "—"
    assert format_cost_delta(0.002, 25) == "+$0.002（+25%）"
    assert format_cost_delta(-0.001, None) == "-$0.001"
    segments = status_segments({"pass": 2, "fail": 1})
    assert [segment[0] for segment in segments] == list(STATUS_ORDER)
    assert segments[0] == ("pass", STATUS_LABELS["pass"], 2, STATUS_COLORS["pass"])
    assert segments[1][2] == 0
    assert segments[2][2] == 1
    assert segments[3][2] == 0
