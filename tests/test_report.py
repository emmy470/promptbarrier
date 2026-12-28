import json
import re
from html import unescape
from io import StringIO
from pathlib import Path
from xml.etree.ElementTree import fromstring

import httpx
import pytest
from rich.console import Console

from promptbarrier.assertions import AssertionResult
from promptbarrier.baseline.diff import evaluate_gate
from promptbarrier.baseline.store import build_baseline
from promptbarrier.config import load_config
from promptbarrier.report import OutputFormat, render_results
from promptbarrier.report.common import summarize
from promptbarrier.report.console import render_console
from promptbarrier.runner.evaluation import CaseResult, evaluate
from promptbarrier.runner.executor import ExecutionResult
from promptbarrier.runner.providers import Completion

EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "gate.yaml"


@pytest.mark.asyncio
async def test_one_evaluation_renders_consistent_reports_in_all_formats() -> None:
    config = load_config(EXAMPLE)
    endpoint = config.endpoints[0].model_copy(
        update={"price_per_1k_input": 1.0, "price_per_1k_output": 0.0}
    )
    thresholds = config.thresholds.model_copy(update={"max_total_cost_increase_pct": 20})
    config = config.model_copy(update={"endpoints": [endpoint], "thresholds": thresholds})
    first, second = config.cases
    previous_config = config.model_copy(
        update={"cases": [first.model_copy(update={"description": "旧合成用例"}), second]}
    )
    previous = build_baseline(
        previous_config,
        [
            CaseResult(
                ExecutionResult(case.id, endpoint.name, 1, 20, Completion(reply, 5, 0), None),
                case.expect,
                assertion=AssertionResult(True),
            )
            for case, reply in zip(
                config.cases, ('{"order_id":"SYNTHETIC-BEFORE","total":199.5}', "7 天"), strict=True
            )
        ],
    )

    requests = 0

    def respond(request: httpx.Request) -> httpx.Response:
        nonlocal requests
        requests += 1
        role = json.loads(request.content)["messages"][0]["role"]
        reply = "SYNTHETIC-RAW-REPLY" if role == "system" else "7 天"
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": reply}}],
                "usage": {"prompt_tokens": 7, "completion_tokens": 0},
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        results = await evaluate(client, config)
    gate = evaluate_gate(config, results, previous)
    reports = {kind: render_results(results, kind, gate=gate) for kind in OutputFormat}

    assert requests == 2
    assert all("SYNTHETIC-RAW-REPLY" not in report for report in reports.values())
    terminal = reports[OutputFormat.TEXT]
    markdown = unescape(reports[OutputFormat.MARKDOWN])
    assert "通过 1 | 失败 1 | 错误 0" in terminal
    assert "通过 1 · 失败 1 · 错误 0" in markdown
    assert f"FAIL {endpoint.name!r} / {first.id!r}" in terminal
    assert f"| {endpoint.name} | {first.id} | FAIL |" in markdown
    assert f"| {endpoint.name} | {second.id} | PASS |" in markdown
    for text in (terminal, markdown):
        assert "25.00%（基线 100.00%，-75.00 个百分点）" in text
        assert "$0.014（基线 $0.01，+0.004 USD，+40%）" in text
        assert "cases_digest_changed" in text and "max_total_cost_increase_pct" in text
        assert "回复须为一个有效的 JSON 值" in text
    assert "门禁退出码 1" in terminal and "门禁退出码 `1`" in markdown

    html = reports[OutputFormat.HTML]
    assert "门禁退出码 1" in html and "max_total_cost_increase_pct" in html
    assert "25.00%" in html and "基线 100.00% · -75.00 个百分点" in html
    assert "$0.014" in html and "基线 $0.01 · +$0.004（+40%）" in html

    document = json.loads(reports[OutputFormat.JSON])
    assert document["summary"] == {"pass": 1, "fail": 1, "error": 0}
    assert [case["status"] for case in document["results"]] == ["fail", "pass"]
    assert document["gate"]["exit_code"] == 1
    comparison = document["gate"]["comparison"]["endpoints"][endpoint.name]
    assert (comparison["pass_rate_delta"], comparison["total_cost_increase_pct"]) == (-0.75, 40)

    suite = fromstring(reports[OutputFormat.JUNIT])
    assert (suite.get("tests"), suite.get("failures"), suite.get("errors")) == ("5", "4", "0")
    properties = {
        item.get("name"): item.get("value") for item in suite.findall("properties/property")
    }
    assert properties == {
        "promptbarrier.cases.pass": "1",
        "promptbarrier.cases.fail": "1",
        "promptbarrier.cases.error": "0",
        "promptbarrier.exit_code": "1",
    }
    failed, passed = suite.findall(f"testcase[@classname='{endpoint.name}']")
    assert failed.get("name") == first.id and failed.find("failure") is not None
    assert passed.get("name") == second.id and not list(passed)
    assert "$0.014（基线 $0.01，+0.004 USD，+40%）" in (suite.findtext("system-out") or "")


def test_markdown_escapes_dynamic_table_cells_and_line_breaks() -> None:
    case_id = "中文 | case\n<em>"
    reason = "缺字段 | [链接](https://example.test/) <img> @name\n`格式` & #1 \x1b[31m"
    result = CaseResult(
        ExecutionResult(case_id, "demo|one", 1, 20, Completion("raw response"), None),
        "pass",
        assertion=AssertionResult(False, reason),
    )

    report = render_results([result], OutputFormat.MARKDOWN)

    assert [line.count("|") for line in report.splitlines() if line.startswith("|")] == [6, 6, 6]
    assert all(
        token not in report for token in ("<img>", "@name", "https://", "\x1b", "raw response")
    )
    assert "中文 | case <em>" in unescape(report)
    assert "缺字段 | [链接](https://example.test/) <img> @name" in unescape(report)


def test_rich_styles_preserve_the_text_report() -> None:
    result = CaseResult(
        ExecutionResult("case", "demo", 1, 20, Completion("reply"), None),
        "pass",
        assertion=AssertionResult(True),
    )
    buffer = StringIO()
    console = Console(file=buffer, force_terminal=True, color_system="standard", no_color=False)
    console.print(render_console([result], summarize([result]), None), soft_wrap=True)

    colored = buffer.getvalue()
    assert "\x1b[" in colored
    assert re.sub(r"\x1b\[[0-9;]*m", "", colored).rstrip("\n") == render_results(
        [result], OutputFormat.TEXT
    )
