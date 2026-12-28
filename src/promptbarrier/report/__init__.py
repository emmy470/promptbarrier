"""Render shared evaluation results for the CLI, desktop and GitHub Action."""

import json
from collections.abc import Sequence
from enum import StrEnum

from promptbarrier.baseline.diff import GateResult
from promptbarrier.report.common import summarize
from promptbarrier.report.console import render_console
from promptbarrier.report.html import render_html
from promptbarrier.report.json_report import json_result
from promptbarrier.report.junit import render_junit
from promptbarrier.report.markdown import render_markdown
from promptbarrier.report.records import Report
from promptbarrier.runner.evaluation import CaseResult


class OutputFormat(StrEnum):
    TEXT = "text"
    MARKDOWN = "markdown"
    HTML = "html"
    JSON = "json"
    JUNIT = "junit"


def render_results(
    results: Sequence[CaseResult], output_format: OutputFormat, *, gate: GateResult | None = None
) -> str:
    summary = summarize(results)
    if output_format == OutputFormat.JSON:
        document: dict[str, object] = {
            "summary": summary,
            "results": [json_result(result) for result in results],
        }
        if gate is not None:
            document["gate"] = gate.model_dump(mode="json")
        return json.dumps(document, indent=2)
    if output_format == OutputFormat.JUNIT:
        return render_junit(results, summary, gate)
    if output_format == OutputFormat.MARKDOWN:
        return render_markdown(results, summary, gate)
    if output_format == OutputFormat.HTML:
        return render_html([Report.from_results(results, summary, gate)])
    return render_console(results, summary, gate).plain
