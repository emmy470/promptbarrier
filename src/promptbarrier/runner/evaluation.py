"""Evaluate model completions against the assertions in a gate configuration."""

from collections.abc import Collection, Iterable
from dataclasses import dataclass
from typing import Literal

import httpx

from promptbarrier.assertions import AssertionResult, evaluate_text
from promptbarrier.assertions.json_schema import evaluate_json_schema
from promptbarrier.assertions.tool_sequence import evaluate_tool_sequence
from promptbarrier.config import ConfigError
from promptbarrier.models import (
    Assertion,
    Case,
    Endpoint,
    GateConfig,
    JsonSchemaAssertion,
    JudgeAssertion,
    TextAssertion,
    ToolSequenceAssertion,
    assertions_of,
)
from promptbarrier.runner.executor import (
    CompletionRequest,
    ExecutionError,
    ExecutionResult,
    execute_requests,
)
from promptbarrier.runner.llm_judge import evaluate_judge, judge_input
from promptbarrier.runner.providers import ProviderResponseError
from promptbarrier.sampling import CaseStatus, effective_samples


@dataclass(frozen=True, slots=True)
class AssertionOutcome:
    """The result of one configured assertion in configuration order."""

    index: int
    type: str
    passed: bool
    reason: str | None = None
    score: float | None = None
    error: ExecutionError | None = None

    @property
    def status(self) -> Literal["pass", "fail", "error"]:
        if self.error is not None:
            return "error"
        return "pass" if self.passed else "fail"

    @property
    def number(self) -> int:
        """One-based assertion number shown in reports and failure summaries."""
        return self.index + 1


@dataclass(frozen=True, slots=True)
class SampleResult:
    sample: int
    execution: ExecutionResult
    expect: Literal["pass", "fail"]
    assertion: AssertionResult | None = None
    error: ExecutionError | None = None
    judge: ExecutionResult | None = None
    assertion_results: tuple[AssertionOutcome, ...] = ()

    @property
    def assertion_status(self) -> Literal["pass", "fail"] | None:
        if self.assertion is None:
            return None
        return "pass" if self.assertion.passed else "fail"

    @property
    def status(self) -> Literal["pass", "fail", "error"]:
        if self.error is not None:
            return "error"
        return "pass" if self.assertion_status == self.expect else "fail"

    @property
    def reason(self) -> str | None:
        if self.error is not None:
            return self.error.message
        if self.status == "pass":
            return None
        assert self.assertion is not None
        if self.assertion.reason is not None:
            return self.assertion.reason
        if self.expect == "fail":
            return "用例预期断言失败，实际通过"
        return "断言未通过"


@dataclass(frozen=True, slots=True)
class CaseResult:
    execution: ExecutionResult
    expect: Literal["pass", "fail"]
    assertion: AssertionResult | None = None
    error: ExecutionError | None = None
    judge: ExecutionResult | None = None
    sample_results: tuple[SampleResult, ...] = ()

    @property
    def samples(self) -> tuple[SampleResult, ...]:
        if self.sample_results:
            return self.sample_results
        return (
            SampleResult(
                sample=self.execution.sample,
                execution=self.execution,
                expect=self.expect,
                assertion=self.assertion,
                error=self.error,
                judge=self.judge,
            ),
        )

    @property
    def total_samples(self) -> int:
        return len(self.samples)

    @property
    def passed_samples(self) -> int:
        return sum(sample.status == "pass" for sample in self.samples)

    @property
    def sample_pass_rate(self) -> float:
        return self.passed_samples / self.total_samples

    @property
    def is_flaky(self) -> bool:
        return self.status == "flaky"

    @property
    def latency_ms(self) -> float:
        return sum(sample.execution.latency_ms for sample in self.samples) / self.total_samples

    @property
    def errors(self) -> tuple[ExecutionError, ...]:
        return tuple(sample.error for sample in self.samples if sample.error is not None)

    @property
    def assertion_status(self) -> Literal["pass", "fail"] | None:
        if self.total_samples == 1:
            return self.samples[0].assertion_status
        if any(sample.error is not None for sample in self.samples):
            return None
        statuses = {sample.assertion_status for sample in self.samples}
        if statuses == {"pass"}:
            return "pass"
        if statuses == {"fail"}:
            return "fail"
        return None

    @property
    def status(self) -> CaseStatus:
        if self.total_samples == 1:
            sample_status = self.samples[0].status
            return sample_status
        if any(sample.error is not None for sample in self.samples):
            return "error"
        passed = self.passed_samples
        if passed == self.total_samples:
            return "pass"
        if passed == 0:
            return "fail"
        return "flaky"

    @property
    def reason(self) -> str | None:
        samples = self.samples
        if len(samples) == 1:
            return samples[0].reason
        non_passed = [
            (index, sample)
            for index, sample in enumerate(samples, start=1)
            if sample.status != "pass"
        ]
        if not non_passed:
            return None
        details = "；".join(
            _sample_failure(index, len(samples), sample) for index, sample in non_passed
        )
        if any(sample.error is not None for _, sample in non_passed):
            return details
        if self.status == "flaky":
            return f"失败样本：{details}"
        return f"全部样本失败：{details}"


def evaluation_error_code(results: Iterable[CaseResult]) -> Literal[2, 3] | None:
    """Distinguish configuration errors from other incomplete evaluations."""
    kinds = {error.kind for result in results for error in result.errors}
    if "config" in kinds:
        return 2
    return 3 if kinds else None


def select_scope(
    config: GateConfig,
    *,
    endpoint_name: str | None = None,
    endpoint_names: Collection[str] | None = None,
    tag: str | None = None,
) -> tuple[list[Endpoint], list[Case]]:
    """Resolve the endpoints and cases whose results belong to the run."""
    if endpoint_name is not None:
        if endpoint_names is not None:
            raise ConfigError("请只使用 endpoint_name 或 endpoint_names 指定端点")
        endpoint_names = (endpoint_name,)
    endpoints = config.endpoints
    if endpoint_names is not None:
        names = set(endpoint_names)
        if not names:
            raise ConfigError("至少选择一个端点")
        endpoints = [endpoint for endpoint in endpoints if endpoint.name in names]
        missing = names - {endpoint.name for endpoint in endpoints}
        if missing:
            requested = ", ".join(map(repr, sorted(missing)))
            raise ConfigError(f"未配置端点 {requested}")
    cases = config.cases if tag is None else [case for case in config.cases if tag in case.tags]
    if not cases:
        raise ConfigError(f"标签 {tag!r} 未匹配任何用例")
    return endpoints, cases


async def evaluate(
    client: httpx.AsyncClient,
    config: GateConfig,
    *,
    endpoint_name: str | None = None,
    endpoint_names: Collection[str] | None = None,
    tag: str | None = None,
) -> list[CaseResult]:
    """Run the selected cases and resolve any judge against the full endpoint list."""
    selected_endpoints, selected_cases = select_scope(
        config, endpoint_name=endpoint_name, endpoint_names=endpoint_names, tag=tag
    )
    endpoints = {endpoint.name: endpoint for endpoint in config.endpoints}
    cases = {case.id: case for case in selected_cases}

    executions = await execute_requests(
        client,
        config.defaults,
        (
            CompletionRequest(endpoint, case.id, case.input, sample)
            for endpoint in selected_endpoints
            for case in cases.values()
            for sample in range(effective_samples(config.defaults, case))
        ),
    )
    judge_requests: dict[tuple[str, str, int], CompletionRequest] = {}
    for execution in executions:
        case = cases[execution.case_id]
        judge_assertion = next(
            (
                assertion
                for assertion in assertions_of(case)
                if isinstance(assertion, JudgeAssertion)
            ),
            None,
        )
        if (
            judge_assertion is not None
            and execution.error is None
            and execution.completion is not None
        ):
            judge_requests[execution.endpoint_name, case.id, execution.sample] = CompletionRequest(
                endpoints[judge_assertion.endpoint],
                case.id,
                judge_input(judge_assertion, case.input, execution.completion.text),
                execution.sample,
            )
    judge_results = await execute_requests(client, config.defaults, judge_requests.values())
    judges = dict(zip(judge_requests, judge_results, strict=True))

    grouped: dict[tuple[str, str], list[ExecutionResult]] = {}
    for execution in executions:
        grouped.setdefault((execution.endpoint_name, execution.case_id), []).append(execution)

    results: list[CaseResult] = []
    for (endpoint_name, case_id), group in grouped.items():
        case = cases[case_id]
        sample_results = tuple(
            _evaluate_sample(
                case,
                execution,
                judges.get((endpoint_name, case_id, execution.sample)),
            )
            for execution in group
        )
        results.append(_aggregate_case(case, sample_results))
    return results


def _evaluate_sample(
    case: Case, execution: ExecutionResult, judge: ExecutionResult | None
) -> SampleResult:
    if execution.error is not None:
        return SampleResult(
            execution.sample, execution, case.expect, error=execution.error, judge=judge
        )

    assert execution.completion is not None
    outcomes: list[AssertionOutcome] = []
    errors: list[ExecutionError] = []
    for index, assertion in enumerate(assertions_of(case)):
        if isinstance(assertion, JudgeAssertion):
            if judge is None:
                error = ExecutionError("response", f"评审端点 {assertion.endpoint} 未返回结果")
                errors.append(error)
                outcomes.append(_error_outcome(index, assertion.type, error))
                continue
            if judge.error is not None:
                errors.append(judge.error)
                outcomes.append(_error_outcome(index, assertion.type, judge.error))
                continue
            assert judge.completion is not None
        try:
            result = _evaluate_assertion(assertion, execution, judge)
        except ConfigError as exc:
            error = ExecutionError("config", str(exc))
            errors.append(error)
            outcomes.append(_error_outcome(index, assertion.type, error))
            continue
        except ProviderResponseError as exc:
            error = ExecutionError("response", str(exc))
            errors.append(error)
            outcomes.append(_error_outcome(index, assertion.type, error))
            continue
        outcomes.append(
            AssertionOutcome(
                index=index,
                type=assertion.type,
                passed=result.passed,
                reason=result.reason,
                score=result.score,
            )
        )

    if errors:
        primary_error = next((error for error in errors if error.kind == "config"), errors[0])
        return SampleResult(
            execution.sample,
            execution,
            case.expect,
            error=primary_error,
            judge=judge,
            assertion_results=tuple(outcomes),
        )

    assertion_result = _combine_outcomes(tuple(outcomes))
    return SampleResult(
        execution.sample,
        execution,
        case.expect,
        assertion=assertion_result,
        judge=judge,
        assertion_results=tuple(outcomes),
    )


def _error_outcome(index: int, assertion_type: str, error: ExecutionError) -> AssertionOutcome:
    return AssertionOutcome(
        index=index,
        type=assertion_type,
        passed=False,
        reason=error.message,
        error=error,
    )


def _evaluate_assertion(
    assertion: Assertion,
    execution: ExecutionResult,
    judge: ExecutionResult | None,
) -> AssertionResult:
    assert execution.completion is not None
    if isinstance(assertion, TextAssertion):
        return evaluate_text(assertion, execution.completion.text)
    if isinstance(assertion, JsonSchemaAssertion):
        return evaluate_json_schema(assertion, execution.completion.text)
    if isinstance(assertion, ToolSequenceAssertion):
        return evaluate_tool_sequence(assertion, execution.completion.tool_calls)
    assert judge is not None and judge.completion is not None
    return evaluate_judge(assertion, judge.completion.text)


def _combine_outcomes(outcomes: tuple[AssertionOutcome, ...]) -> AssertionResult:
    if len(outcomes) == 1:
        outcome = outcomes[0]
        return AssertionResult(outcome.passed, outcome.reason, outcome.score)
    score = next((outcome.score for outcome in outcomes if outcome.score is not None), None)
    passed = all(outcome.passed for outcome in outcomes)
    if passed:
        return AssertionResult(True, score=score)
    reasons = [
        f"断言 {outcome.number}（{outcome.type}）：{outcome.reason or '未通过'}"
        for outcome in outcomes
        if not outcome.passed
    ]
    return AssertionResult(False, "；".join(reasons), score)


def _aggregate_case(case: Case, sample_results: tuple[SampleResult, ...]) -> CaseResult:
    ordered = tuple(sorted(sample_results, key=lambda sample: sample.sample))
    first = ordered[0]
    errors = [sample.error for sample in ordered if sample.error is not None]
    primary_error = next((error for error in errors if error.kind == "config"), None)
    if primary_error is None and errors:
        primary_error = errors[0]
    return CaseResult(
        first.execution,
        case.expect,
        assertion=first.assertion,
        error=primary_error,
        judge=first.judge,
        sample_results=ordered,
    )


def _sample_failure(index: int, total: int, sample: SampleResult) -> str:
    label = f"样本 {index}/{total}"
    if sample.error is not None:
        return f"{label} 执行失败：{sample.error.message}"
    if sample.assertion is not None:
        reason = sample.assertion.reason or (
            "用例预期断言失败，实际通过" if sample.expect == "fail" else "断言未通过"
        )
    else:
        reason = "用例未获得有效断言结果"
    return f"{label}：{reason}"
