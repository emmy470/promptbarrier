"""Render JUnit XML from the same case results and gate diagnostics."""

import re
from collections.abc import Sequence
from xml.etree.ElementTree import Element, SubElement, tostring

from promptbarrier.baseline.diff import GateResult
from promptbarrier.report.common import (
    assertion_counts,
    assertion_line,
    gate_lines,
    has_multiple_assertions,
    is_sampled,
    issue_location,
    sampling_line,
    single_line,
)
from promptbarrier.runner.evaluation import CaseResult

_INVALID_XML_CHAR = re.compile(r"[^\x09\x0a\x0d\x20-\ud7ff\ue000-\ufffd\U00010000-\U0010ffff]")


def render_junit(
    results: Sequence[CaseResult], summary: dict[str, int], gate: GateResult | None
) -> str:
    sampled = is_sampled(results) or "flaky" in summary
    multiple_assertions = has_multiple_assertions(results)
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
    if multiple_assertions:
        total, passed, failed, errored = assertion_counts(
            [sample for result in results for sample in result.samples]
        )
        for suffix, value in (
            ("total", total),
            ("passed", passed),
            ("failed", failed),
            ("error", errored),
        ):
            SubElement(
                properties,
                "property",
                name=f"promptbarrier.assertions.{suffix}",
                value=str(value),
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
        diagnostic_lines: list[str] = []
        if result.total_samples > 1:
            diagnostic = (
                f"样本 {result.passed_samples}/{result.total_samples} 通过"
                f"（{result.status.upper()}）"
            )
            if result.reason is not None:
                diagnostic += f"\n{result.reason}"
            diagnostic_lines.append(diagnostic)
        if any(len(sample.assertion_results) > 1 for sample in result.samples):
            diagnostic_lines.extend(_assertion_diagnostics(result))
        if diagnostic_lines:
            SubElement(case, "system-out").text = _INVALID_XML_CHAR.sub(
                "\ufffd", "\n".join(diagnostic_lines)
            )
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


def _assertion_diagnostics(result: CaseResult) -> list[str]:
    lines: list[str] = []
    for sample_index, sample in enumerate(result.samples, start=1):
        if result.total_samples > 1:
            lines.append(f"样本 {sample_index}/{result.total_samples}（{sample.status.upper()}）")
            indent = "  "
        else:
            indent = ""
        if sample.assertion_results:
            lines.extend(
                f"{indent}{assertion_line(outcome)}" for outcome in sample.assertion_results
            )
            continue
        reason = single_line(sample.reason or "无有效断言结果")
        lines.append(f"{indent}未执行断言 — {reason}")
    return lines
