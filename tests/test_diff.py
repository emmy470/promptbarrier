from dataclasses import replace
from pathlib import Path
from typing import Literal

import pytest

from promptbarrier.assertions import AssertionResult
from promptbarrier.baseline.diff import compare_baselines, evaluate_gate
from promptbarrier.baseline.store import build_baseline
from promptbarrier.config import load_config
from promptbarrier.models import Case, GateConfig, Thresholds
from promptbarrier.runner.evaluation import CaseResult
from promptbarrier.runner.executor import ExecutionError, ExecutionResult
from promptbarrier.runner.providers import Completion

EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "gate.yaml"


def observation(
    endpoint: str,
    case: Case,
    *,
    passed: bool = True,
    latency_ms: float = 200,
    input_tokens: int | None = 5,
    reply: str = "synthetic reply",
) -> CaseResult:
    return CaseResult(
        ExecutionResult(case.id, endpoint, 1, latency_ms, Completion(reply, input_tokens, 0), None),
        case.expect,
        assertion=AssertionResult(passed),
    )


@pytest.fixture
def config() -> GateConfig:
    config = load_config(EXAMPLE)
    endpoint = config.endpoints[0].model_copy(
        update={"price_per_1k_input": 1.0, "price_per_1k_output": 0.0}
    )
    return config.model_copy(update={"baseline": None, "endpoints": [endpoint]})


@pytest.fixture
def observations(config: GateConfig) -> list[CaseResult]:
    return [observation(config.endpoints[0].name, case) for case in config.cases]


def scoped_thresholds(config: GateConfig, **values: object) -> GateConfig:
    return config.model_copy(update={"thresholds": Thresholds.model_validate(values)})


def test_compares_endpoint_and_case_additions_removals_and_metric_changes(
    config: GateConfig,
) -> None:
    endpoint = config.endpoints[0]
    kept, removed = config.cases
    added = removed.model_copy(update={"id": "new-case"})
    previous_endpoints = [endpoint, endpoint.model_copy(update={"name": "retired"})]
    current_endpoints = [endpoint.model_copy(update={"name": "new"}), endpoint]
    previous = build_baseline(
        config.model_copy(update={"endpoints": previous_endpoints}),
        [observation(item.name, case) for item in previous_endpoints for case in config.cases],
    )
    current = build_baseline(
        config.model_copy(update={"endpoints": current_endpoints, "cases": [kept, added]}),
        [
            observation(
                item.name,
                case,
                passed=case == added,
                input_tokens=6,
                latency_ms=250,
                reply="changed",
            )
            for item in current_endpoints
            for case in (kept, added)
        ],
    )

    difference = compare_baselines(previous, current)
    assert difference.cases_digest_changed
    assert list(difference.endpoints) == [endpoint.name, "new", "retired"]
    assert difference.endpoints["new"].change == "added"
    assert difference.endpoints["retired"].change == "removed"
    main = difference.endpoints[endpoint.name]
    assert main.change == "changed"
    assert main.pass_rate_delta == -0.75
    assert main.p95_latency_delta_ms == 50
    assert main.total_cost_delta_usd == 0.002
    assert main.total_cost_increase_pct == 20
    assert main.cases[added.id].change == "added"
    assert main.cases[removed.id].change == "removed"
    match = main.cases[kept.id]
    assert match.baseline is not None and match.baseline.status == "pass"
    assert match.current is not None and match.current.status == "fail"
    assert match.current.tokens.input == 6
    assert (match.change, match.output_changed, match.latency_delta_ms, match.cost_delta_usd) == (
        "changed",
        True,
        50,
        0.001,
    )

    identical = compare_baselines(previous, previous)
    assert not identical.cases_digest_changed
    assert identical.endpoints[endpoint.name].change == "unchanged"
    assert identical.endpoints[endpoint.name].cases[kept.id].output_changed is False


@pytest.mark.parametrize(("minimum", "exit_code"), [(None, 1), (0, 0), (0.75, 0), (0.76, 1)])
def test_ordinary_failure_contributes_to_weighted_pass_rate(
    config: GateConfig, observations: list[CaseResult], minimum: float | None, exit_code: int
) -> None:
    first, second = observations
    settings = scoped_thresholds(config, min_pass_rate=minimum, fail_on_critical_tag=True)
    gate = evaluate_gate(settings, [first, replace(second, assertion=AssertionResult(False))])

    assert gate.exit_code == exit_code
    assert gate.endpoints[config.endpoints[0].name].pass_rate == 0.75
    assert [issue.rule for issue in gate.issues] == (["min_pass_rate"] if exit_code else [])


@pytest.mark.parametrize("enabled", [False, True])
def test_critical_failure_has_an_independent_gate(
    config: GateConfig, observations: list[CaseResult], enabled: bool
) -> None:
    first, second = observations
    settings = scoped_thresholds(config, min_pass_rate=0.25, fail_on_critical_tag=enabled)
    gate = evaluate_gate(settings, [replace(first, assertion=AssertionResult(False)), second])

    assert gate.exit_code == int(enabled)
    if enabled:
        (issue,) = gate.issues
        assert (issue.rule, issue.case_id) == ("fail_on_critical_tag", first.execution.case_id)
    else:
        assert not gate.issues


def test_critical_negative_expectation_counts_as_pass(config: GateConfig) -> None:
    critical, ordinary = config.cases
    critical = critical.model_copy(update={"expect": "fail"})
    settings = config.model_copy(update={"cases": [critical, ordinary]})
    endpoint = settings.endpoints[0].name
    gate = evaluate_gate(
        settings, [observation(endpoint, critical, passed=False), observation(endpoint, ordinary)]
    )

    assert gate.exit_code == 0
    assert not gate.issues


@pytest.mark.parametrize(("limit", "exit_code"), [(0.005, 0), (0.004999, 1)])
def test_case_cost_ceiling_includes_exact_limit(
    config: GateConfig, observations: list[CaseResult], limit: float, exit_code: int
) -> None:
    gate = evaluate_gate(scoped_thresholds(config, max_case_cost_usd=limit), observations)

    assert gate.exit_code == exit_code
    assert len(gate.issues) == len(config.cases) * exit_code
    assert all(issue.rule == "max_case_cost_usd" and issue.case_id for issue in gate.issues)


@pytest.mark.parametrize(("limit", "exit_code"), [(200, 0), (199.999, 1)])
def test_p95_latency_ceiling_includes_exact_limit(
    config: GateConfig, observations: list[CaseResult], limit: float, exit_code: int
) -> None:
    gate = evaluate_gate(scoped_thresholds(config, max_p95_latency_ms=limit), observations)

    assert gate.exit_code == exit_code
    assert [issue.rule for issue in gate.issues] == (["max_p95_latency_ms"] if exit_code else [])


@pytest.mark.parametrize(
    ("previous_tokens", "current_tokens", "limit", "growth", "exit_code"),
    [
        (5, 6, 20, 20, 0),
        (5, 6, 19.999, 20, 1),
        (5, 4, 0, -20, 0),
        (0, 0, 0, 0, 0),
        (0, 1, 100, None, 1),
    ],
)
def test_total_cost_growth_handles_exact_and_zero_baselines(
    config: GateConfig,
    previous_tokens: int,
    current_tokens: int,
    limit: float,
    growth: float | None,
    exit_code: int,
) -> None:
    endpoint = config.endpoints[0].name
    previous = build_baseline(
        config, [observation(endpoint, case, input_tokens=previous_tokens) for case in config.cases]
    )
    current = [observation(endpoint, case, input_tokens=current_tokens) for case in config.cases]
    gate = evaluate_gate(
        scoped_thresholds(config, max_total_cost_increase_pct=limit), current, previous
    )

    assert gate.exit_code == exit_code
    assert gate.comparison is not None
    assert gate.comparison.endpoints[endpoint].total_cost_increase_pct == growth
    assert [issue.rule for issue in gate.issues] == (
        ["max_total_cost_increase_pct"] if exit_code else []
    )


def test_unavailable_costs_warn_instead_of_becoming_zero(
    config: GateConfig, observations: list[CaseResult]
) -> None:
    endpoint = config.endpoints[0].name
    settings = scoped_thresholds(config, max_case_cost_usd=0.005, max_total_cost_increase_pct=20)
    previous = build_baseline(config, observations)
    current = [observation(endpoint, case, input_tokens=None) for case in config.cases]
    gate = evaluate_gate(settings, current, previous)

    assert gate.exit_code == 0
    assert gate.endpoints[endpoint].total_cost_usd is None
    assert gate.comparison is not None
    delta = gate.comparison.endpoints[endpoint]
    assert delta.total_cost_delta_usd is delta.total_cost_increase_pct is None
    assert {issue.rule for issue in gate.issues} == {
        "max_case_cost_usd",
        "max_total_cost_increase_pct",
    }
    assert all(issue.level == "warn" for issue in gate.issues)


def test_first_run_warns_and_still_checks_absolute_thresholds(
    config: GateConfig, observations: list[CaseResult]
) -> None:
    settings = scoped_thresholds(config, max_case_cost_usd=0, max_total_cost_increase_pct=0)
    gate = evaluate_gate(settings, observations)

    assert gate.exit_code == 1
    assert gate.comparison is None
    assert {issue.rule: issue.level for issue in gate.issues} == {
        "baseline_missing": "warn",
        "max_case_cost_usd": "fail",
    }


def test_removed_cases_and_stale_digest_warn_without_blocking(
    config: GateConfig, observations: list[CaseResult]
) -> None:
    previous = build_baseline(config, observations)
    first, removed = config.cases
    settings = config.model_copy(update={"cases": [first]})
    gate = evaluate_gate(settings, observations[:1], previous)

    assert gate.exit_code == 0
    assert [(issue.rule, issue.level, issue.case_id) for issue in gate.issues] == [
        ("case_removed", "warn", removed.id),
        ("cases_digest_changed", "warn", None),
    ]
    assert "baseline update" in gate.issues[1].message


def test_digest_change_with_the_same_case_ids_warns(
    config: GateConfig, observations: list[CaseResult]
) -> None:
    previous = build_baseline(config, observations)
    first, second = config.cases
    settings = config.model_copy(update={"cases": [first.model_copy(update={"weight": 2}), second]})
    gate = evaluate_gate(settings, observations, previous)

    assert gate.exit_code == 0
    assert [issue.rule for issue in gate.issues] == ["cases_digest_changed"]


def test_filters_keep_global_digest_and_do_not_misreport_omitted_ids(
    config: GateConfig, observations: list[CaseResult]
) -> None:
    endpoint = config.endpoints[0]
    extra = endpoint.model_copy(update={"name": "other"})
    settings = scoped_thresholds(
        config.model_copy(update={"endpoints": [endpoint, extra]}), max_total_cost_increase_pct=0
    )
    previous = build_baseline(
        settings, [*observations, *(observation(extra.name, case) for case in settings.cases)]
    )
    tag_run = evaluate_gate(
        settings, observations[:1], previous, endpoint_name=endpoint.name, tag="critical"
    )

    assert tag_run.exit_code == 0
    assert tag_run.comparison is not None and not tag_run.comparison.cases_digest_changed
    assert list(tag_run.comparison.endpoints) == [endpoint.name]
    compared = tag_run.comparison.endpoints[endpoint.name]
    assert compared.change == "unchanged"
    assert compared.baseline is compared.total_cost_delta_usd is None
    assert list(compared.cases) == [config.cases[0].id]
    assert [issue.rule for issue in tag_run.issues] == ["cost_growth_skipped_scope"]

    endpoint_run = evaluate_gate(settings, observations, previous, endpoint_name=endpoint.name)
    assert endpoint_run.comparison is not None
    assert list(endpoint_run.comparison.endpoints) == [endpoint.name]
    assert endpoint_run.comparison.endpoints[endpoint.name].total_cost_increase_pct == 0
    assert not endpoint_run.issues


@pytest.mark.parametrize(("kind", "exit_code"), [("timeout", 3), ("transport", 3), ("config", 2)])
def test_execution_errors_are_not_compared_as_assertion_failures(
    config: GateConfig,
    observations: list[CaseResult],
    kind: Literal["timeout", "transport", "config"],
    exit_code: int,
) -> None:
    previous = build_baseline(config, observations)
    first, second = observations
    error = replace(first, assertion=None, error=ExecutionError(kind, "synthetic error"))
    failure = replace(second, assertion=AssertionResult(False))
    gate = evaluate_gate(config, [error, failure], previous)

    assert gate.exit_code == exit_code
    assert gate.comparison is None
    assert not gate.endpoints and not gate.issues
