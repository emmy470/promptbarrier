"""The public JSON representation shared by live reports and saved evaluations."""

from collections.abc import Iterable, Sequence

from promptbarrier.runner.evaluation import CaseResult, SampleResult
from promptbarrier.runner.executor import ExecutionResult


def _request_metrics(execution: ExecutionResult) -> dict[str, object]:
    completion = execution.completion
    return {
        "endpoint": execution.endpoint_name,
        "attempts": execution.attempts,
        "latency_ms": execution.latency_ms,
        "tokens": {
            "input": completion.input_tokens if completion is not None else None,
            "output": completion.output_tokens if completion is not None else None,
        },
    }


def json_result(result: CaseResult) -> dict[str, object]:
    if result.total_samples > 1:
        return _json_sampled_result(result)
    return {
        **_request_metrics(result.execution),
        "case_id": result.execution.case_id,
        "status": result.status,
        "expect": result.expect,
        "assertion_status": result.assertion_status,
        "reason": result.reason,
        "score": result.assertion.score if result.assertion is not None else None,
        "error_kind": result.error.kind if result.error is not None else None,
        "http_status": result.error.http_status if result.error is not None else None,
        "judge": _request_metrics(result.judge) if result.judge is not None else None,
        "assertions": _json_assertions(result.samples[0]),
    }


def _json_sampled_result(result: CaseResult) -> dict[str, object]:
    samples = result.samples
    first = result.execution
    judge_executions = [sample.judge for sample in samples if sample.judge is not None]
    scores = [
        sample.assertion.score
        for sample in samples
        if sample.assertion is not None and sample.assertion.score is not None
    ]
    return {
        "endpoint": first.endpoint_name,
        "attempts": sum(sample.execution.attempts for sample in samples),
        "latency_ms": result.latency_ms,
        "tokens": _sum_tokens([sample.execution for sample in samples]),
        "case_id": first.case_id,
        "status": result.status,
        "expect": result.expect,
        "assertion_status": result.assertion_status,
        "reason": result.reason,
        "score": sum(scores) / len(scores) if scores else None,
        "error_kind": result.error.kind if result.error is not None else None,
        "http_status": result.error.http_status if result.error is not None else None,
        "judge": _aggregate_request_metrics(judge_executions) if judge_executions else None,
        "sample_count": result.total_samples,
        "passed_samples": result.passed_samples,
        "sample_pass_rate": result.sample_pass_rate,
        "samples": [_json_sample(sample, index) for index, sample in enumerate(samples, start=1)],
    }


def _json_sample(sample: SampleResult, index: int) -> dict[str, object]:
    return {
        "sample": index,
        **_request_metrics(sample.execution),
        "status": sample.status,
        "expect": sample.expect,
        "assertion_status": sample.assertion_status,
        "reason": sample.reason,
        "score": sample.assertion.score if sample.assertion is not None else None,
        "error_kind": sample.error.kind if sample.error is not None else None,
        "http_status": sample.error.http_status if sample.error is not None else None,
        "judge": _request_metrics(sample.judge) if sample.judge is not None else None,
        "assertions": _json_assertions(sample),
    }


def _json_assertions(sample: SampleResult) -> list[dict[str, object]]:
    return [
        {
            "number": outcome.number,
            "type": outcome.type,
            "status": outcome.status,
            "score": outcome.score,
            "reason": outcome.reason,
            "error_kind": outcome.error.kind if outcome.error is not None else None,
        }
        for outcome in sample.assertion_results
    ]


def _sum_known(values: Iterable[int | None]) -> int | None:
    total: int | None = 0
    for value in values:
        if value is None:
            return None
        assert total is not None
        total += value
    return total


def _sum_tokens(executions: Sequence[ExecutionResult]) -> dict[str, int | None]:
    completion_tokens = [
        (
            execution.completion.input_tokens,
            execution.completion.output_tokens,
        )
        if execution.completion is not None
        else (None, None)
        for execution in executions
    ]
    return {
        "input": _sum_known(token[0] for token in completion_tokens),
        "output": _sum_known(token[1] for token in completion_tokens),
    }


def _aggregate_request_metrics(executions: Sequence[ExecutionResult]) -> dict[str, object]:
    return {
        "endpoint": executions[0].endpoint_name,
        "attempts": sum(execution.attempts for execution in executions),
        "latency_ms": sum(execution.latency_ms for execution in executions) / len(executions),
        "tokens": _sum_tokens(executions),
    }
