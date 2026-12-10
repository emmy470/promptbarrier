"""Render JUnit XML from the same case results and gate diagnostics."""

import re
from collections.abc import Sequence
from xml.etree.ElementTree import Element, SubElement, tostring

from promptbarrier.baseline.diff import GateResult
from promptbarrier.report.common import gate_lines, issue_location
from promptbarrier.runner.evaluation import CaseResult

_INVALID_XML_CHAR = re.compile(r"[^\x09\x0a\x0d\x20-\ud7ff\ue000-\ufffd\U00010000-\U0010ffff]")


def render_junit(
    results: Sequence[CaseResult], summary: dict[str, int], gate: GateResult | None
) -> str:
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
    if gate is not None:
        SubElement(
            properties, "property", name="promptbarrier.exit_code", value=str(gate.exit_code)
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
            SubElement(case, "error", type=result.error.kind, message=reason).text = reason
        elif result.status == "fail":
            SubElement(case, "failure", message=reason).text = reason
    for issue in violations:
        case = SubElement(
            suite,
            "testcase",
            classname="promptbarrier.gate",
            name=_INVALID_XML_CHAR.sub("\ufffd", issue_location(issue)),
        )
        SubElement(case, "failure", message=_INVALID_XML_CHAR.sub("\ufffd", issue.message))
    if gate is not None:
        SubElement(suite, "system-out").text = _INVALID_XML_CHAR.sub(
            "\ufffd", "\n".join(gate_lines(gate))
        )
    xml: bytes = tostring(suite, encoding="ascii", xml_declaration=True)
    return xml.decode("ascii")
