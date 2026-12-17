"""Compare evaluation snapshots and apply the configured gate rules."""

from collections.abc import Collection, Iterator, Sequence
from fractions import Fraction
from typing import Literal

from pydantic import BaseModel, Field

from promptbarrier.baseline.store import build_baseline, cases_digest
from promptbarrier.models import (
    Baseline,
    BaselineCase,
    BaselineEndpoint,
    Case,
    GateConfig,
    Thresholds,
)
from promptbarrier.runner.evaluation import CaseResult, evaluation_error_code, select_scope
from promptbarrier.sampling import (
    baseline_case_counts,
    case_accepted,
    is_critical,
    sample_rate_meets,
)

Change = Literal["added", "removed", "changed", "unchanged"]


class CaseDiff(BaseModel):
    change: Change
    baseline: BaselineCase | None
    current: BaselineCase | None
    latency_delta_ms: float | None
    cost_delta_usd: float | None
    output_changed: bool | None


class EndpointMetrics(BaseModel):
    pass_rate: float
    p95_latency_ms: float
    total_cost_usd: float | None


class EndpointDiff(BaseModel):
    change: Change
    baseline: EndpointMetrics | None
    current: EndpointMetrics | None
    pass_rate_delta: float | None
    p95_latency_delta_ms: float | None
    total_cost_delta_usd: float | None
    total_cost_increase_pct: float | None
    cases: dict[str, CaseDiff]


class BaselineDiff(BaseModel):
    cases_digest_changed: bool
    endpoints: dict[str, EndpointDiff]


class GateIssue(BaseModel):
    rule: str
    message: str
    level: Literal["fail", "warn"] = "fail"
    endpoint: str | None = None
    case_id: str | None = None


class GateResult(BaseModel):
    exit_code: Literal[0, 1, 2, 3]
    endpoints: dict[str, EndpointMetrics] = Field(default_factory=dict)
    comparison: BaselineDiff | None = None
    issues: list[GateIssue] = Field(default_factory=list)


def compare_baselines(
    baseline: Baseline,
    current: Baseline,
    *,
    endpoint_name: str | None = None,
    endpoint_names: Collection[str] | None = None,
    excluded_case_ids: Collection[str] = (),
) -> BaselineDiff:
    """Compare snapshots. Exclude unevaluated case IDs from the reference snapshot."""
    names = baseline.endpoints.keys() | current.endpoints.keys()
    if endpoint_name is not None:
        names &= {endpoint_name}
    if endpoint_names is not None:
        names.intersection_update(endpoint_names)
    return BaselineDiff(
        cases_digest_changed=baseline.cases_digest != current.cases_digest,
        endpoints={
            name: _compare_endpoint(
                baseline.endpoints.get(name), current.endpoints.get(name), excluded_case_ids
            )
            for name in sorted(names)
        },
    )


def evaluate_gate(
    config: GateConfig,
    results: Sequence[CaseResult],
    baseline: Baseline | None = None,
    *,
    endpoint_name: str | None = None,
    endpoint_names: Collection[str] | None = None,
    tag: str | None = None,
) -> GateResult:
    """Apply the gate to a run, using absolute limits even without a baseline."""
    endpoints, selected_cases = select_scope(
        config, endpoint_name=endpoint_name, endpoint_names=endpoint_names, tag=tag
    )
    error_code = evaluation_error_code(results)
    if error_code is not None:
        return GateResult(exit_code=error_code)

    cases = {case.id: case for case in selected_cases}
    all_case_ids = {case.id for case in config.cases}
    excluded_case_ids = all_case_ids - cases.keys()
    scope = config.model_copy(update={"endpoints": endpoints, "cases": selected_cases})
    current = build_baseline(scope, results)

    issues: list[GateIssue] = []
    comparison = None
    growth_limit = config.thresholds.max_total_cost_increase_pct
    if baseline is None:
        if config.baseline is not None or growth_limit is not None:
            issues.append(
                GateIssue(rule="baseline_missing", level="warn", message="缺少基线，跳过基线对比")
            )
    else:
        comparison = compare_baselines(
            baseline,
            current,
            endpoint_name=endpoint_name,
            endpoint_names=endpoint_names,
            excluded_case_ids=excluded_case_ids,
        )
        if excluded_case_ids:
            comparison.cases_digest_changed = baseline.cases_digest != cases_digest(config.cases)
            if growth_limit is not None:
                issues.append(
                    GateIssue(
                        rule="cost_growth_skipped_scope",
                        level="warn",
                        message="本次仅运行部分用例，跳过与全量基线的总费用涨幅检查",
                    )
                )
        issues.extend(_baseline_issues(baseline, comparison, all_case_ids))

    for name, endpoint in current.endpoints.items():
        issues.extend(_absolute_issues(config.thresholds, name, endpoint, cases))
        if growth_limit is not None and baseline is not None and not excluded_case_ids:
            previous = baseline.endpoints.get(name)
            issue = _growth_issue(growth_limit, name, previous, endpoint)
            if issue is not None:
                issues.append(issue)

    return GateResult(
        exit_code=1 if any(issue.level == "fail" for issue in issues) else 0,
        endpoints={name: _metrics(endpoint) for name, endpoint in current.endpoints.items()},
        comparison=comparison,
        issues=issues,
    )


def _compare_endpoint(
    baseline: BaselineEndpoint | None,
    current: BaselineEndpoint | None,
    excluded_case_ids: Collection[str],
) -> EndpointDiff:
    previous_cases = {
        key: case
        for key, case in (baseline.cases if baseline is not None else {}).items()
        if key not in excluded_case_ids
    }
    current_cases = current.cases if current is not None else {}
    previous_metrics = (
        _metrics(baseline) if baseline is not None and not excluded_case_ids else None
    )
    current_metrics = _metrics(current) if current is not None else None
    metrics_to_compare = current_metrics if not excluded_case_ids else None
    change = _change(
        (previous_cases, previous_metrics) if baseline is not None else None,
        (current_cases, metrics_to_compare) if current is not None else None,
    )
    pass_rate_delta = p95_delta = cost_delta = None
    growth = None
    if previous_metrics is not None and current_metrics is not None:
        pass_rate_delta = _delta(previous_metrics.pass_rate, current_metrics.pass_rate)
        p95_delta = _delta(previous_metrics.p95_latency_ms, current_metrics.p95_latency_ms)
        cost_delta = _delta(previous_metrics.total_cost_usd, current_metrics.total_cost_usd)
        growth = _cost_growth(previous_metrics.total_cost_usd, current_metrics.total_cost_usd)
    return EndpointDiff(
        change=change,
        baseline=previous_metrics,
        current=current_metrics,
        pass_rate_delta=pass_rate_delta,
        p95_latency_delta_ms=p95_delta,
        total_cost_delta_usd=cost_delta,
        total_cost_increase_pct=_float_growth(growth),
        cases={
            key: _compare_case(previous_cases.get(key), current_cases.get(key))
            for key in sorted(previous_cases.keys() | current_cases.keys())
        },
    )


def _compare_case(baseline: BaselineCase | None, current: BaselineCase | None) -> CaseDiff:
    latency_delta = cost_delta = None
    output_changed = None
    if baseline is not None and current is not None:
        latency_delta = _delta(baseline.latency_ms, current.latency_ms)
        cost_delta = _delta(baseline.cost_usd, current.cost_usd)
        output_changed = baseline.output_digest != current.output_digest
    return CaseDiff(
        change=_change(baseline, current),
        baseline=baseline,
        current=current,
        latency_delta_ms=latency_delta,
        cost_delta_usd=cost_delta,
        output_changed=output_changed,
    )


def _change(baseline: object, current: object) -> Change:
    if baseline is None:
        return "added"
    if current is None:
        return "removed"
    return "unchanged" if baseline == current else "changed"


def _metrics(endpoint: BaselineEndpoint) -> EndpointMetrics:
    return EndpointMetrics(
        pass_rate=endpoint.pass_rate,
        p95_latency_ms=endpoint.p95_latency_ms,
        total_cost_usd=endpoint.total_cost_usd,
    )


def _delta(baseline: float | None, current: float | None) -> float | None:
    if baseline is None or current is None:
        return None
    return float(Fraction(str(current)) - Fraction(str(baseline)))


def _cost_growth(baseline: float | None, current: float | None) -> Fraction | None:
    if baseline is None or current is None:
        return None
    if baseline == 0:
        return Fraction(0) if current == 0 else None
    previous = Fraction(str(baseline))
    return (Fraction(str(current)) - previous) * 100 / previous


def _float_growth(growth: Fraction | None) -> float | None:
    if growth is None:
        return None
    try:
        return float(growth)
    except OverflowError:
        return None


def _baseline_issues(
    baseline: Baseline, comparison: BaselineDiff, case_ids: set[str]
) -> Iterator[GateIssue]:
    removed = {key for endpoint in baseline.endpoints.values() for key in endpoint.cases} - case_ids
    for case_id in sorted(removed):
        yield GateIssue(
            rule="case_removed", level="warn", case_id=case_id, message="用例已删除，请在 PR 中说明"
        )
    if comparison.cases_digest_changed:
        yield GateIssue(
            rule="cases_digest_changed",
            level="warn",
            message="用例指纹已变化，请通过 baseline update 更新基线",
        )


def _absolute_issues(
    thresholds: Thresholds, name: str, endpoint: BaselineEndpoint, cases: dict[str, Case]
) -> Iterator[GateIssue]:
    minimum = 1.0 if thresholds.min_pass_rate is None else thresholds.min_pass_rate
    unaccepted = [
        case_id
        for case_id, observed in endpoint.cases.items()
        if not case_accepted(
            observed.status,
            baseline_case_counts(observed)[1],
            baseline_case_counts(observed)[0],
            cases[case_id],
            thresholds,
        )
    ]
    if minimum == 1 and unaccepted:
        yield GateIssue(rule="min_pass_rate", endpoint=name, message="门禁要求全部用例达到预期")
    elif endpoint.pass_rate < minimum:
        yield GateIssue(
            rule="min_pass_rate",
            endpoint=name,
            message=f"加权通过率 {endpoint.pass_rate} 低于下限 {minimum}",
        )
    for case_id, observed in endpoint.cases.items():
        if observed.status != "flaky" or is_critical(cases[case_id]):
            continue
        total, passed = baseline_case_counts(observed)
        if not sample_rate_meets(passed, total, thresholds.min_sample_pass_rate):
            yield GateIssue(
                rule="min_sample_pass_rate",
                endpoint=name,
                case_id=case_id,
                message=f"样本通过率 {passed}/{total} 低于下限 {thresholds.min_sample_pass_rate:g}",
            )
    max_latency = thresholds.max_p95_latency_ms
    if max_latency is not None and endpoint.p95_latency_ms > max_latency:
        yield GateIssue(
            rule="max_p95_latency_ms",
            endpoint=name,
            message=f"P95 延迟 {endpoint.p95_latency_ms:g} ms 超过上限 {max_latency:g} ms",
        )
    max_cost = thresholds.max_case_cost_usd
    for case_id, observed in endpoint.cases.items():
        if (
            thresholds.fail_on_critical_tag
            and observed.status in {"fail", "flaky"}
            and "critical" in cases[case_id].tags
        ):
            if observed.status == "flaky":
                total, passed = baseline_case_counts(observed)
                message = f"关键用例样本不稳定（{passed}/{total} 通过），要求全部样本通过"
            else:
                message = "关键用例失败"
            yield GateIssue(
                rule="fail_on_critical_tag", endpoint=name, case_id=case_id, message=message
            )
        if max_cost is None:
            continue
        if observed.cost_usd is None:
            yield GateIssue(
                rule="max_case_cost_usd",
                level="warn",
                endpoint=name,
                case_id=case_id,
                message="缺少 token 用量或单价，无法检查单用例费用",
            )
        elif observed.cost_usd > max_cost:
            yield GateIssue(
                rule="max_case_cost_usd",
                endpoint=name,
                case_id=case_id,
                message=f"单用例累计费用 ${observed.cost_usd:g} 超过上限 ${max_cost:g}",
            )


def _growth_issue(
    limit: float, name: str, baseline: BaselineEndpoint | None, current: BaselineEndpoint
) -> GateIssue | None:
    previous = baseline.total_cost_usd if baseline is not None else None
    cost = current.total_cost_usd
    rule = "max_total_cost_increase_pct"
    if previous is None or cost is None:
        return GateIssue(
            rule=rule, level="warn", endpoint=name, message="缺少端点基线或费用，无法检查总费用涨幅"
        )
    growth = _cost_growth(previous, cost)
    if growth is None or growth > Fraction(str(limit)):
        return GateIssue(
            rule=rule,
            endpoint=name,
            message=f"总费用从 ${previous:g} 变为 ${cost:g}，超过涨幅上限 {limit:g}%",
        )
    return None
