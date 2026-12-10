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
    Case,
    Endpoint,
    GateConfig,
    JsonSchemaAssertion,
    JudgeAssertion,
    TextAssertion,
    ToolSequenceAssertion,
)
from promptbarrier.runner.executor import (
    CompletionRequest,
    ExecutionError,
    ExecutionResult,
    execute_requests,
)
from promptbarrier.runner.llm_judge import evaluate_judge, judge_input
from promptbarrier.runner.providers import ProviderResponseError


@dataclass(frozen=True, slots=True)
class CaseResult:
    execution: ExecutionResult
    expect: Literal["pass", "fail"]
    assertion: AssertionResult | None = None
    error: ExecutionError | None = None
    judge: ExecutionResult | None = None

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
        return self.assertion.reason or "用例预期断言失败，实际通过"


def evaluation_error_code(results: Iterable[CaseResult]) -> Literal[2, 3] | None:
    """Distinguish configuration errors from other incomplete evaluations."""
    kinds = {result.error.kind for result in results if result.error is not None}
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
            CompletionRequest(endpoint, case.id, case.input)
            for endpoint in selected_endpoints
            for case in cases.values()
        ),
    )
    judge_requests: dict[tuple[str, str], CompletionRequest] = {}
    for execution in executions:
        case = cases[execution.case_id]
        assertion = case.assertion
        if isinstance(assertion, JudgeAssertion) and execution.completion is not None:
            judge_requests[execution.endpoint_name, case.id] = CompletionRequest(
                endpoints[assertion.endpoint],
                case.id,
                judge_input(assertion, case.input, execution.completion.text),
            )
    judge_results = await execute_requests(client, config.defaults, judge_requests.values())
    judges = dict(zip(judge_requests, judge_results, strict=True))

    return [
        _evaluate_case(
            cases[execution.case_id],
            execution,
            judges.get((execution.endpoint_name, execution.case_id)),
        )
        for execution in executions
    ]


def _evaluate_case(
    case: Case, execution: ExecutionResult, judge: ExecutionResult | None
) -> CaseResult:
    error = execution.error or (judge.error if judge is not None else None)
    if error is not None:
        return CaseResult(execution, case.expect, error=error, judge=judge)

    assert execution.completion is not None
    try:
        if isinstance(case.assertion, TextAssertion):
            result = evaluate_text(case.assertion, execution.completion.text)
        elif isinstance(case.assertion, JsonSchemaAssertion):
            result = evaluate_json_schema(case.assertion, execution.completion.text)
        elif isinstance(case.assertion, ToolSequenceAssertion):
            result = evaluate_tool_sequence(case.assertion, execution.completion.tool_calls)
        else:
            assert judge is not None and judge.completion is not None
            result = evaluate_judge(case.assertion, judge.completion.text)
    except ConfigError as exc:
        return CaseResult(execution, case.expect, error=ExecutionError("config", str(exc)))
    except ProviderResponseError as exc:
        return CaseResult(
            execution, case.expect, error=ExecutionError("response", str(exc)), judge=judge
        )
    return CaseResult(execution, case.expect, assertion=result, judge=judge)
