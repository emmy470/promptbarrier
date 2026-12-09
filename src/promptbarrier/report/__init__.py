"""Render shared evaluation results in the CLI's four report formats."""

import json
from collections.abc import Sequence
from enum import StrEnum

from promptbarrier.baseline.diff import GateResult
from promptbarrier.report.common import summarize
from promptbarrier.report.console import render_console
from promptbarrier.report.junit import render_junit
from promptbarrier.report.markdown import render_markdown
from promptbarrier.runner.evaluation import CaseResult
from promptbarrier.runner.executor import ExecutionResult


class OutputFormat(StrEnum):
    TEXT = "text"
    MARKDOWN = "markdown"
    JSON = "json"
    JUNIT = "junit"


def render_results(
    results: Sequence[CaseResult], output_format: OutputFormat, *, gate: GateResult | None = None
) -> str:
    summary = summarize(results)
    if output_format == OutputFormat.JSON:
        document: dict[str, object] = {
            "summary": summary,
            "results": [_json_result(result) for result in results],
        }
        if gate is not None:
            document["gate"] = gate.model_dump(mode="json")
        return json.dumps(document, indent=2)
    if output_format == OutputFormat.JUNIT:
        return render_junit(results, summary, gate)
    if output_format == OutputFormat.MARKDOWN:
        return render_markdown(results, summary, gate)
    return render_console(results, summary, gate).plain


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


def _json_result(result: CaseResult) -> dict[str, object]:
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
    }
