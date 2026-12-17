"""Render JUnit XML from the same case results and gate diagnostics."""

import re
from collections.abc import Sequence
from xml.etree.ElementTree import Element, SubElement, tostring

from promptbarrier.baseline.diff import GateResult
from promptbarrier.report.common import gate_lines, is_sampled, issue_location, sampling_line
from promptbarrier.runner.evaluation import CaseResult

_INVALID_XML_CHAR = re.compile(r"[^\x09\x0a\x0d\x20-\ud7ff\ue000-\ufffd\U00010000-\U0010ffff]")


def render_junit(
    results: Sequence[CaseResult], summary: dict[str, int], gate: GateResult | None
) -> str:
    sampled = is_sampled(results) or "flaky" in summary
    violations = [issue for issue in gate.issues if issue.level == "fail"] if gate else []
    suite = Element(
        "testsuite",
        name="promptbarrier",
        tests=str(len(results) + len(violations)),
        failures=str(summary["fail"] + len(violations)),
        errors=str(summary["error"]),
    )
    properties = SubElement(suite, "properties")
    for status, count in summary.items():
        SubElement(properties, "property", name=f"promptbarrier.cases.{status}", value=str(count))
    if sampled:
        SubElement(
            properties,
            "property",
            name="promptbarrier.samples.total",
            value=str(sum(result.total_samples for result in results)),
        )
        SubElement(
            properties,
            "property",
            name="promptbarrier.samples.passed",
            value=str(sum(result.passed_samples for result in results)),
        )
    if gate is not None:
        SubElement(
            properties, "property", name="promptbarrier.exit_code", value=str(gate.exit_code)
        )

    for result in results:
        execution = result.execution
        attributes = {
            "classname": _INVALID_XML_CHAR.sub("\ufffd", execution.endpoint_name),
            "name": _INVALID_XML_CHAR.sub("\ufffd", execution.case_id),
            "time": f"{result.latency_ms / 1000:.6f}",
        }
        if result.total_samples > 1:
            attributes["sample_count"] = str(result.total_samples)
            attributes["passed_samples"] = str(result.passed_samples)
        case = SubElement(suite, "testcase", attributes)
        reason = _INVALID_XML_CHAR.sub("\ufffd", result.reason or "")
        if result.error is not None:
            SubElement(case, "error", type=result.error.kind, message=reason).text = reason
        elif result.status == "fail":
            SubElement(case, "failure", message=reason).text = reason
        if result.total_samples > 1:
            diagnostic = (
                f"样本 {result.passed_samples}/{result.total_samples} 通过"
                f"（{result.status.upper()}）"
            )
            if result.reason is not None:
                diagnostic += f"\n{result.reason}"
            SubElement(case, "system-out").text = _INVALID_XML_CHAR.sub("\ufffd", diagnostic)
    for issue in violations:
        case = SubElement(
            suite,
            "testcase",
            classname="promptbarrier.gate",
            name=_INVALID_XML_CHAR.sub("\ufffd", issue_location(issue)),
        )
        SubElement(case, "failure", message=_INVALID_XML_CHAR.sub("\ufffd", issue.message))
    if gate is not None or sampled:
        system_lines: list[str] = []
        if sampled:
            system_lines.append(sampling_line(results))
        if gate is not None:
            system_lines.extend(gate_lines(gate))
        SubElement(suite, "system-out").text = _INVALID_XML_CHAR.sub(
            "\ufffd", "\n".join(system_lines)
        )
    xml: bytes = tostring(suite, encoding="ascii", xml_declaration=True)
    return xml.decode("ascii")
