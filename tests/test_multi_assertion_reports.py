import json
from collections.abc import Callable
from html import unescape
from typing import Any
from xml.etree.ElementTree import fromstring

import httpx
import pytest

from promptbarrier.assertions import AssertionResult
from promptbarrier.baseline.diff import evaluate_gate
from promptbarrier.models import GateConfig
from promptbarrier.report import OutputFormat, render_results
from promptbarrier.runner.evaluation import (
    AssertionOutcome,
    CaseResult,
    SampleResult,
    evaluate,
)
from promptbarrier.runner.executor import ExecutionResult
from promptbarrier.runner.providers import Completion


def endpoint(name: str) -> dict[str, object]:
    return {
        "name": name,
        "provider": "openai-compatible",
        "base_url": f"https://{name}.example.test/v1",
        "model": f"synthetic-{name}",
    }


def completion(text: str) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "choices": [{"message": {"content": text}}],
            "usage": {"prompt_tokens": 5, "completion_tokens": 0},
        },
    )


async def evaluate_document(
    document: dict[str, Any], respond: Callable[[httpx.Request], httpx.Response]
) -> tuple[GateConfig, list[CaseResult]]:
    config = GateConfig.model_validate(document)
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        results = await evaluate(client, config, endpoint_names=["candidate"])
    return config, results


@pytest.mark.asyncio
async def test_all_report_formats_preserve_ordered_multi_assertion_results() -> None:
    case_id = "multi|case <em>"
    raw_reply = "SECRET-RAW FORBIDDEN"
    document: dict[str, Any] = {
        "version": 1,
        "endpoints": [endpoint("candidate"), endpoint("review")],
        "cases": [
            {
                "id": case_id,
                "input": {"messages": [{"role": "user", "content": "evaluate"}]},
                "assert": [
                    {"type": "exact", "value": raw_reply},
                    {
                        "type": "llm_judge",
                        "endpoint": "review",
                        "rubric": "确认回答质量",
                        "min_score": 0.8,
                    },
                    {"type": "not_regex", "value": "FORBIDDEN"},
                ],
            }
        ],
    }

    def respond(request: httpx.Request) -> httpx.Response:
        if request.url.host == "review.example.test":
            material = json.loads(json.loads(request.content)["messages"][1]["content"])
            assert material["candidate_output"] == raw_reply
            return completion('{"score":0.5}')
        return completion(raw_reply)

    config, results = await evaluate_document(document, respond)
    gate = evaluate_gate(config, results, endpoint_names=["candidate"])
    reports = {
        output_format: render_results(results, output_format, gate=gate)
        for output_format in OutputFormat
    }

    assert gate.exit_code == 1
    assert all(raw_reply not in report for report in reports.values())

    terminal = reports[OutputFormat.TEXT]
    assert "FAIL 'candidate' / 'multi|case <em>'" in terminal
    assert "  断言 1（exact） PASS\n" in terminal
    assert "  断言 2（llm_judge） FAIL 得分 0.5 — 评审得分 0.5 低于最低分 0.8\n" in terminal
    assert "  断言 3（not_regex） FAIL — 回复匹配了禁止的正则表达式\n" in terminal

    markdown = reports[OutputFormat.MARKDOWN]
    assert "### 逐断言结果" in markdown
    detail_section = markdown.split("### 逐断言结果", 1)[1].split("###", 1)[0]
    detail_lines = [line for line in detail_section.splitlines() if line.startswith("|")]
    assert len(detail_lines) == 5
    assert all(line.count("|") == 8 for line in detail_lines)
    assert "<em>" not in markdown
    decoded = unescape(markdown)
    assert f"| candidate | {case_id} | 1 | exact | PASS | — | — |" in decoded
    assert (
        f"| candidate | {case_id} | 2 | llm_judge | FAIL | 0.5 | 评审得分 0.5 低于最低分 0.8 |"
    ) in decoded
    assert (
        f"| candidate | {case_id} | 3 | not_regex | FAIL | — | 回复匹配了禁止的正则表达式 |"
    ) in decoded

    document_json = json.loads(reports[OutputFormat.JSON])
    (case_result,) = document_json["results"]
    assert case_result["assertions"] == [
        {
            "number": 1,
            "type": "exact",
            "status": "pass",
            "score": None,
            "reason": None,
            "error_kind": None,
        },
        {
            "number": 2,
            "type": "llm_judge",
            "status": "fail",
            "score": 0.5,
            "reason": "评审得分 0.5 低于最低分 0.8",
            "error_kind": None,
        },
        {
            "number": 3,
            "type": "not_regex",
            "status": "fail",
            "score": None,
            "reason": "回复匹配了禁止的正则表达式",
            "error_kind": None,
        },
    ]

    suite = fromstring(reports[OutputFormat.JUNIT])
    properties = {
        item.get("name"): item.get("value") for item in suite.findall("properties/property")
    }
    assert properties["promptbarrier.assertions.total"] == "3"
    assert properties["promptbarrier.assertions.passed"] == "1"
    assert properties["promptbarrier.assertions.failed"] == "2"
    assert properties["promptbarrier.assertions.error"] == "0"
    testcase = suite.find("testcase")
    assert testcase is not None and testcase.find("failure") is not None
    diagnostic = testcase.findtext("system-out") or ""
    assert "断言 1（exact） PASS" in diagnostic
    assert "断言 2（llm_judge） FAIL 得分 0.5" in diagnostic
    assert "断言 3（not_regex） FAIL" in diagnostic


@pytest.mark.asyncio
async def test_sampled_multi_assertion_reports_keep_sample_order_and_scores() -> None:
    document: dict[str, Any] = {
        "version": 1,
        "defaults": {"concurrency": 1, "samples": 2},
        "endpoints": [endpoint("candidate"), endpoint("review")],
        "cases": [
            {
                "id": "sampled-multi",
                "input": {"messages": [{"role": "user", "content": "evaluate"}]},
                "assert": [
                    {"type": "exact", "value": "SYNTHETIC-OK"},
                    {
                        "type": "llm_judge",
                        "endpoint": "review",
                        "rubric": "确认回答质量",
                        "min_score": 0.8,
                    },
                    {"type": "not_regex", "value": "SYNTHETIC-BAD"},
                ],
            }
        ],
    }
    candidate_replies = iter(["SYNTHETIC-OK", "SYNTHETIC-BAD"])

    def respond(request: httpx.Request) -> httpx.Response:
        if request.url.host == "review.example.test":
            material = json.loads(json.loads(request.content)["messages"][1]["content"])
            score = 0.9 if material["candidate_output"] == "SYNTHETIC-OK" else 0.4
            return completion(json.dumps({"score": score}))
        return completion(next(candidate_replies))

    config, results = await evaluate_document(document, respond)
    gate = evaluate_gate(config, results, endpoint_names=["candidate"])
    reports = {
        output_format: render_results(results, output_format, gate=gate)
        for output_format in OutputFormat
    }

    assert gate.exit_code == 1
    assert all("SYNTHETIC-" not in report for report in reports.values())

    terminal = reports[OutputFormat.TEXT]
    assert "FLAKY 'candidate' / 'sampled-multi'（样本 1/2 通过）" in terminal
    assert "  样本 1/2（PASS）" in terminal
    assert "    断言 2（llm_judge） PASS 得分 0.9" in terminal
    assert "  样本 2/2（FAIL）" in terminal
    assert ("    断言 2（llm_judge） FAIL 得分 0.4 — 评审得分 0.4 低于最低分 0.8") in terminal

    markdown = unescape(reports[OutputFormat.MARKDOWN])
    assert "| 端点 | 用例 | 样本 | 断言 | 类型 | 状态 | 得分 | 说明 |" in markdown
    assert "| candidate | sampled-multi | 1/2 | 1 | exact | PASS | — | — |" in markdown
    assert (
        "| candidate | sampled-multi | 2/2 | 2 | llm_judge | FAIL | 0.4 | "
        "评审得分 0.4 低于最低分 0.8 |"
    ) in markdown

    case_result = json.loads(reports[OutputFormat.JSON])["results"][0]
    assert case_result["status"] == "flaky"
    assert "assertions" not in case_result
    first, second = case_result["samples"]
    assert [item["status"] for item in first["assertions"]] == ["pass", "pass", "pass"]
    assert [item["score"] for item in first["assertions"]] == [None, 0.9, None]
    assert [item["status"] for item in second["assertions"]] == ["fail", "fail", "fail"]
    assert [item["score"] for item in second["assertions"]] == [None, 0.4, None]
    assert [item["number"] for item in second["assertions"]] == [1, 2, 3]

    suite = fromstring(reports[OutputFormat.JUNIT])
    properties = {
        item.get("name"): item.get("value") for item in suite.findall("properties/property")
    }
    assert properties["promptbarrier.samples.total"] == "2"
    assert properties["promptbarrier.samples.passed"] == "1"
    assert properties["promptbarrier.assertions.total"] == "6"
    assert properties["promptbarrier.assertions.passed"] == "3"
    assert properties["promptbarrier.assertions.failed"] == "3"
    assert properties["promptbarrier.assertions.error"] == "0"
    testcase = suite.find("testcase")
    assert testcase is not None
    diagnostic = testcase.findtext("system-out") or ""
    assert "样本 1/2（PASS）" in diagnostic
    assert "样本 2/2（FAIL）" in diagnostic
    assert "断言 2（llm_judge） PASS 得分 0.9" in diagnostic
    assert "断言 2（llm_judge） FAIL 得分 0.4" in diagnostic


@pytest.mark.asyncio
async def test_sampled_multi_assertion_reports_mark_samples_without_assertions() -> None:
    document: dict[str, Any] = {
        "version": 1,
        "defaults": {"concurrency": 1, "samples": 2},
        "endpoints": [endpoint("candidate")],
        "cases": [
            {
                "id": "mixed-error",
                "input": {"messages": [{"role": "user", "content": "evaluate"}]},
                "assert": [
                    {"type": "contains", "value": "OK"},
                    {"type": "not_regex", "value": "BAD"},
                ],
            }
        ],
    }
    replies: list[httpx.Response] = [completion("OK"), httpx.Response(403)]

    config, results = await evaluate_document(document, lambda _: replies.pop(0))
    gate = evaluate_gate(config, results, endpoint_names=["candidate"])
    reports = {
        output_format: render_results(results, output_format, gate=gate)
        for output_format in OutputFormat
    }

    assert gate.exit_code == 3
    assert "样本 2/2（ERROR）" in reports[OutputFormat.TEXT]
    assert "未执行断言 — 端点 candidate 返回 HTTP 403" in reports[OutputFormat.TEXT]

    markdown = unescape(reports[OutputFormat.MARKDOWN])
    assert (
        "| candidate | mixed-error | 2/2 | — | — | ERROR | — | 端点 candidate 返回 HTTP 403 |"
    ) in markdown

    case_result = json.loads(reports[OutputFormat.JSON])["results"][0]
    assert len(case_result["samples"][0]["assertions"]) == 2
    assert case_result["samples"][1]["assertions"] == []

    suite = fromstring(reports[OutputFormat.JUNIT])
    testcase = suite.find("testcase")
    assert testcase is not None
    diagnostic = testcase.findtext("system-out") or ""
    assert "样本 2/2（ERROR）" in diagnostic
    assert "未执行断言 — 端点 candidate 返回 HTTP 403" in diagnostic


@pytest.mark.asyncio
async def test_reports_keep_results_when_some_assertions_error() -> None:
    document: dict[str, Any] = {
        "version": 1,
        "endpoints": [endpoint("candidate"), endpoint("review")],
        "cases": [
            {
                "id": "partial-errors",
                "input": {"messages": [{"role": "user", "content": "evaluate"}]},
                "assert": [
                    {"type": "exact", "value": '"OK"'},
                    {"type": "json_schema", "json_schema": {"$ref": "#/$defs/missing"}},
                    {
                        "type": "llm_judge",
                        "endpoint": "review",
                        "rubric": "确认回答质量",
                        "min_score": 0.8,
                    },
                    {"type": "not_regex", "value": "BAD"},
                ],
            }
        ],
    }

    def respond(request: httpx.Request) -> httpx.Response:
        if request.url.host == "review.example.test":
            return httpx.Response(403)
        return completion('"OK"')

    config, results = await evaluate_document(document, respond)
    gate = evaluate_gate(config, results, endpoint_names=["candidate"])
    reports = {
        output_format: render_results(results, output_format, gate=gate)
        for output_format in OutputFormat
    }

    assert gate.exit_code == 2
    terminal = reports[OutputFormat.TEXT]
    assert "  断言 1（exact） PASS\n" in terminal
    assert (
        "  断言 2（json_schema） ERROR（config） — JSON Schema 引用无法在本地解析\n"
    ) in terminal
    assert "  断言 3（llm_judge） ERROR（http） — 端点 review 返回 HTTP 403\n" in terminal
    assert "  断言 4（not_regex） PASS\n" in terminal

    markdown = unescape(reports[OutputFormat.MARKDOWN])
    assert "| candidate | partial-errors | 2 | json_schema | ERROR（config） |" in markdown
    assert "| candidate | partial-errors | 3 | llm_judge | ERROR（http） |" in markdown
    assert "| candidate | partial-errors | 1 | exact | PASS |" in markdown
    assert "| candidate | partial-errors | 4 | not_regex | PASS |" in markdown

    case_result = json.loads(reports[OutputFormat.JSON])["results"][0]
    assert [item["status"] for item in case_result["assertions"]] == [
        "pass",
        "error",
        "error",
        "pass",
    ]
    assert [item["error_kind"] for item in case_result["assertions"]] == [
        None,
        "config",
        "http",
        None,
    ]

    suite = fromstring(reports[OutputFormat.JUNIT])
    properties = {
        item.get("name"): item.get("value") for item in suite.findall("properties/property")
    }
    assert properties["promptbarrier.assertions.total"] == "4"
    assert properties["promptbarrier.assertions.passed"] == "2"
    assert properties["promptbarrier.assertions.failed"] == "0"
    assert properties["promptbarrier.assertions.error"] == "2"
    testcase = suite.find("testcase")
    assert testcase is not None and testcase.find("error[@type='config']") is not None
    diagnostic = testcase.findtext("system-out") or ""
    assert "断言 2（json_schema） ERROR（config）" in diagnostic
    assert "断言 3（llm_judge） ERROR（http）" in diagnostic
    assert "断言 4（not_regex） PASS" in diagnostic


@pytest.mark.asyncio
async def test_single_assertion_report_structure_remains_compatible() -> None:
    document: dict[str, Any] = {
        "version": 1,
        "endpoints": [endpoint("candidate")],
        "cases": [
            {
                "id": "single",
                "input": {"messages": [{"role": "user", "content": "evaluate"}]},
                "assert": {"type": "exact", "value": "OK"},
            }
        ],
    }
    config, results = await evaluate_document(document, lambda _: completion("OK"))
    gate = evaluate_gate(config, results, endpoint_names=["candidate"])
    reports = {
        output_format: render_results(results, output_format, gate=gate)
        for output_format in OutputFormat
    }

    assert "  断言 " not in reports[OutputFormat.TEXT]
    assert "### 逐断言结果" not in reports[OutputFormat.MARKDOWN]
    case_result = json.loads(reports[OutputFormat.JSON])["results"][0]
    assert "sample_count" not in case_result
    assert case_result["assertions"] == [
        {
            "number": 1,
            "type": "exact",
            "status": "pass",
            "score": None,
            "reason": None,
            "error_kind": None,
        }
    ]
    suite = fromstring(reports[OutputFormat.JUNIT])
    properties = {
        item.get("name"): item.get("value") for item in suite.findall("properties/property")
    }
    assert not any(name.startswith("promptbarrier.assertions.") for name in properties)
    testcase = suite.find("testcase")
    assert testcase is not None and not list(testcase)


def test_markdown_escapes_per_assertion_table_cells_and_line_breaks() -> None:
    reason = "缺字段 | [链接](https://example.test/) <img> @name\n`格式` & #1 \x1b[31m"
    execution = ExecutionResult("case|id", "demo|one", 1, 20, Completion("raw response"), None)
    sample = SampleResult(
        sample=0,
        execution=execution,
        expect="pass",
        assertion=AssertionResult(False, reason),
        assertion_results=(
            AssertionOutcome(0, "exact", True),
            AssertionOutcome(1, "not_regex", False, reason),
        ),
    )
    result = CaseResult(
        execution,
        "pass",
        assertion=AssertionResult(False, reason),
        sample_results=(sample,),
    )

    report = render_results([result], OutputFormat.MARKDOWN)

    lines = [line for line in report.splitlines() if line.startswith("|")]
    assert [line.count("|") for line in lines] == [6, 6, 6, 8, 8, 8, 8]
    assert all(
        token not in report for token in ("<img>", "@name", "https://", "\x1b", "raw response")
    )
    decoded = unescape(report)
    assert "| demo|one | case|id | 2 | not_regex | FAIL | — |" in decoded
    assert "缺字段 | [链接](https://example.test/) <img> @name `格式` & #1" in decoded
