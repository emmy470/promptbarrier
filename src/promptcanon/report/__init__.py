"""Render a run in the CLI's text, JSON, and JUnit formats."""

import json
import re
from collections import Counter
from collections.abc import Sequence
from enum import StrEnum
from xml.etree.ElementTree import Element, SubElement, tostring

from promptcanon.baseline.diff import GateIssue, GateResult
from promptcanon.runner.evaluation import CaseResult
from promptcanon.runner.executor import ExecutionResult

_INVALID_XML_CHAR = re.compile(r"[^\x09\x0a\x0d\x20-\ud7ff\ue000-\ufffd\U00010000-\U0010ffff]")


class OutputFormat(StrEnum):
    TEXT = "text"
    JSON = "json"
    JUNIT = "junit"


def render_results(
    results: Sequence[CaseResult], output_format: OutputFormat, *, gate: GateResult | None = None
) -> str:
    counts: Counter[str] = Counter(result.status for result in results)
    summary = {status: counts[status] for status in ("pass", "fail", "error")}
    if output_format == OutputFormat.JSON:
        document: dict[str, object] = {
            "summary": summary,
            "results": [_json_result(result) for result in results],
        }
        if gate is not None:
            document["gate"] = gate.model_dump(mode="json")
        return json.dumps(document, indent=2)
    if output_format == OutputFormat.JUNIT:
        return _junit(results, summary, gate)

    lines = []
    for result in results:
        execution = result.execution
        line = f"{result.status.upper()} {execution.endpoint_name!r} / {execution.case_id!r}"
        reason = result.reason
        if reason is not None:
            line += f" — {reason}"
        lines.append(line)
    lines.append(f"通过 {summary['pass']} | 失败 {summary['fail']} | 错误 {summary['error']}")
    if gate is not None:
        lines.extend(_gate_lines(gate))
    return "\n".join(lines)


def _gate_lines(gate: GateResult) -> list[str]:
    lines = []
    for name, endpoint in gate.endpoints.items():
        cost = endpoint.total_cost_usd
        cost_text = "未知" if cost is None else f"${cost:g}"
        lines.append(
            f"{name!r} | 加权通过率 {endpoint.pass_rate:.2%} | "
            f"P95 {endpoint.p95_latency_ms:g} ms | 总费用 {cost_text}"
        )
    lines.extend(
        f"{issue.level.upper()} {_issue_location(issue)} — {issue.message}" for issue in gate.issues
    )
    lines.append(f"门禁退出码 {gate.exit_code}")
    return lines


def _issue_location(issue: GateIssue) -> str:
    fields = [issue.rule]
    fields.extend(repr(value) for value in (issue.endpoint, issue.case_id) if value is not None)
    return " / ".join(fields)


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


def _junit(results: Sequence[CaseResult], summary: dict[str, int], gate: GateResult | None) -> str:
    violations = [issue for issue in gate.issues if issue.level == "fail"] if gate else []
    suite = Element(
        "testsuite",
        name="promptcanon",
        tests=str(len(results) + len(violations)),
        failures=str(summary["fail"] + len(violations)),
        errors=str(summary["error"]),
    )
    for result in results:
        execution = result.execution
        case = SubElement(
            suite,
            "testcase",
            classname=_INVALID_XML_CHAR.sub("\ufffd", execution.endpoint_name),
            name=_INVALID_XML_CHAR.sub("\ufffd", execution.case_id),
            time=f"{execution.latency_ms / 1000:.6f}",
        )
        reason = _INVALID_XML_CHAR.sub("\ufffd", result.reason or "")
        if result.error is not None:
            SubElement(case, "error", type=result.error.kind, message=reason)
        elif result.status == "fail":
            SubElement(case, "failure", message=reason)
    for issue in violations:
        case = SubElement(
            suite,
            "testcase",
            classname="promptcanon.gate",
            name=_INVALID_XML_CHAR.sub("\ufffd", _issue_location(issue)),
        )
        SubElement(case, "failure", message=_INVALID_XML_CHAR.sub("\ufffd", issue.message))
    if gate is not None:
        SubElement(suite, "system-out").text = _INVALID_XML_CHAR.sub(
            "\ufffd", "\n".join(_gate_lines(gate))
        )
    xml: bytes = tostring(suite, encoding="ascii", xml_declaration=True)
    return xml.decode("ascii")
