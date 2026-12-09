import asyncio
import json
import re
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock
from xml.etree.ElementTree import fromstring

import httpx
import pytest
import yaml
from typer.testing import CliRunner, Result

from promptbarrier import cli
from promptbarrier.assertions import AssertionResult
from promptbarrier.baseline.store import build_baseline, write_baseline
from promptbarrier.models import GateConfig
from promptbarrier.runner import evaluation, executor, providers


def endpoint(name: str) -> dict[str, str]:
    return {
        "name": name,
        "provider": "openai-compatible",
        "base_url": f"https://{name}.example.test/v1",
        "model": f"synthetic-{name}",
    }


@pytest.fixture
def document() -> dict[str, Any]:
    return {
        "version": 1,
        "endpoints": [endpoint("candidate")],
        "cases": [
            {
                "id": "order-summary",
                "tags": ["critical"],
                "input": {"messages": [{"role": "user", "content": "Return the order as JSON"}]},
                "assert": {
                    "type": "json_schema",
                    "json_schema": {"type": "object", "required": ["order_id"]},
                },
            }
        ],
    }


@pytest.fixture
def judge_document(document: dict[str, Any]) -> dict[str, Any]:
    document["endpoints"].append(endpoint("review"))
    document["cases"][0]["assert"] = {
        "type": "llm_judge",
        "endpoint": "review",
        "rubric": "确认回答包含订单标识",
        "min_score": 0.8,
    }
    return document


def completion(text: str) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "choices": [{"message": {"content": text}}],
            "usage": {"prompt_tokens": 5, "completion_tokens": 0},
        },
    )


def invoke_run(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    document: dict[str, Any],
    respond: Callable[[httpx.Request], httpx.Response | Awaitable[httpx.Response]],
    *args: str,
) -> Result:
    path = tmp_path / "gate.yaml"
    path.write_text(yaml.safe_dump(document, allow_unicode=True), encoding="utf-8")

    def client() -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.MockTransport(respond))

    monkeypatch.setattr(cli, "AsyncClient", client)
    return CliRunner().invoke(cli.app, ["run", "--config", str(path), *args])


def reject_request(request: httpx.Request) -> httpx.Response:
    pytest.fail("configuration error should be reported before this request")


def record_baseline(document: dict[str, Any], path: Path, *, tokens: int, reply: str) -> None:
    settings = GateConfig.model_validate(document)
    results = [
        evaluation.CaseResult(
            executor.ExecutionResult(
                case.id, endpoint.name, 1, 20.0, providers.Completion(reply, tokens, 0), None
            ),
            case.expect,
            assertion=AssertionResult(True),
        )
        for endpoint in settings.endpoints
        for case in settings.cases
    ]
    write_baseline(path, build_baseline(settings, results))


def test_run_identifies_the_case_when_a_prompt_regresses(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, document: dict[str, Any]
) -> None:
    def respond(request: httpx.Request) -> httpx.Response:
        messages = json.loads(request.content)["messages"]
        if messages[0]["content"] == "Return the order as JSON":
            return completion('{"order_id":"DEMO-001"}')
        return completion("Order DEMO-001")

    passing = invoke_run(tmp_path, monkeypatch, document, respond)
    assert passing.exit_code == 0
    assert "PASS 'candidate' / 'order-summary'" in passing.stdout

    document["cases"][0]["input"]["messages"][0]["content"] = "Summarize the order in plain text"
    failing = invoke_run(tmp_path, monkeypatch, document, respond)

    assert failing.exit_code == 1
    assert "FAIL 'candidate' / 'order-summary'" in failing.stdout
    assert "有效的 JSON" in failing.stdout
    assert "DEMO-001" not in failing.stdout


@pytest.mark.parametrize(
    ("reply", "status", "actual"), [("DENIED", "pass", "fail"), ("OK", "fail", "pass")]
)
def test_run_uses_the_declared_expectation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    document: dict[str, Any],
    reply: str,
    status: str,
    actual: str,
) -> None:
    document["cases"][0].update({"assert": {"type": "exact", "value": "OK"}, "expect": "fail"})

    result = invoke_run(
        tmp_path, monkeypatch, document, lambda _: completion(reply), "--format", "json"
    )

    assert result.exit_code == (0 if status == "pass" else 1)
    output = json.loads(result.stdout)
    assert output["summary"][status] == 1
    (case,) = output["results"]
    assert (case["status"], case["expect"], case["assertion_status"]) == (status, "fail", actual)
    assert case["tokens"] == {"input": 5, "output": 0}
    if status == "fail":
        assert "用例预期断言失败" in case["reason"]


@pytest.mark.parametrize(
    ("args", "message"),
    [
        (("--endpoint", "missing"), "未配置端点"),
        (("--tag", "missing"), "未匹配任何用例"),
        (("--concurrency", "0"), "--concurrency"),
    ],
)
def test_run_rejects_invalid_selections_and_options(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    document: dict[str, Any],
    args: tuple[str, ...],
    message: str,
) -> None:
    result = invoke_run(tmp_path, monkeypatch, document, reject_request, *args)

    assert result.exit_code == 2
    error_text = re.sub(r"\x1b\[[0-9;]*m", "", result.stderr)
    assert message in error_text


def test_run_rejects_an_invalid_gate_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, document: dict[str, Any]
) -> None:
    document["version"] = 99
    result = invoke_run(tmp_path, monkeypatch, document, reject_request)

    assert result.exit_code == 2
    assert "version" in result.stderr


def test_run_reports_an_unresolved_schema_reference_as_config_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, document: dict[str, Any]
) -> None:
    document["cases"][0]["assert"]["json_schema"] = {"$ref": "#/$defs/missing"}
    result = invoke_run(tmp_path, monkeypatch, document, lambda _: completion("{}"))

    assert result.exit_code == 2
    assert "ERROR 'candidate' / 'order-summary'" in result.stdout
    assert "本地解析" in result.stdout


def test_run_prioritizes_config_errors_over_other_execution_errors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, document: dict[str, Any]
) -> None:
    key = "PROMPTBARRIER_TEST_RUN_MISSING_KEY"
    monkeypatch.delenv(key, raising=False)
    document["endpoints"][0]["api_key_env"] = key
    document["endpoints"].append(endpoint("rejected"))

    def respond(request: httpx.Request) -> httpx.Response:
        assert request.url.host == "rejected.example.test"
        return httpx.Response(403)

    result = invoke_run(tmp_path, monkeypatch, document, respond, "--format", "json")

    assert result.exit_code == 2
    assert [case["error_kind"] for case in json.loads(result.stdout)["results"]] == [
        "config",
        "http",
    ]


def test_run_junit_distinguishes_failures_from_execution_errors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, document: dict[str, Any]
) -> None:
    document["endpoints"].append(endpoint("rejected"))
    document["cases"][0]["id"] = "订单 & 用例\x01"

    def respond(request: httpx.Request) -> httpx.Response:
        if request.url.host == "rejected.example.test":
            return httpx.Response(403, text="synthetic private error body")
        return completion("{}")

    result = invoke_run(tmp_path, monkeypatch, document, respond, "--format", "junit")

    assert result.exit_code == 3
    suite = fromstring(result.stdout)
    assert (suite.tag, suite.get("tests"), suite.get("failures"), suite.get("errors")) == (
        "testsuite",
        "2",
        "1",
        "1",
    )
    failed, errored = suite.findall("testcase")
    assert failed.get("name") == "订单 & 用例\ufffd"
    assert failed.find("failure") is not None
    assert errored.find("error[@type='http']") is not None
    assert "synthetic private error body" not in result.stdout


def test_run_markdown_keeps_the_execution_error_and_exit_code(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, document: dict[str, Any]
) -> None:
    result = invoke_run(
        tmp_path, monkeypatch, document, lambda _: httpx.Response(403), "--format", "markdown"
    )

    assert result.exit_code == 3
    assert result.stdout.startswith("## promptbarrier 评测报告")
    assert "通过 0 · 失败 0 · 错误 1" in result.stdout
    assert "| candidate | order-summary | ERROR |" in result.stdout
    assert "HTTP 403" in result.stdout and "门禁退出码 `3`" in result.stdout


def test_run_times_out_without_applying_a_negative_expectation_to_errors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, document: dict[str, Any]
) -> None:
    document["defaults"] = {"timeout_s": 0.025}
    document["cases"][0]["expect"] = "fail"
    monkeypatch.setattr(executor, "sleep", AsyncMock())

    async def respond(request: httpx.Request) -> httpx.Response:
        await asyncio.sleep(1)
        return completion("{}")

    result = invoke_run(tmp_path, monkeypatch, document, respond, "--format", "json")

    assert result.exit_code == 3
    (case,) = json.loads(result.stdout)["results"]
    assert (case["status"], case["error_kind"], case["attempts"]) == ("error", "timeout", 3)
    assert case["assertion_status"] is None


@pytest.mark.parametrize(
    ("http_statuses", "judge_reply", "exit_code", "status", "score", "error_kind"),
    [
        ([200], '{"score":0.8}', 0, "pass", 0.8, None),
        ([429, 200], '{"score":0.8}', 0, "pass", 0.8, None),
        ([200], '{"score":0.5}', 1, "fail", 0.5, None),
        ([200], '{"score":true}', 3, "error", None, "response"),
        ([403], "invalid", 3, "error", None, "http"),
    ],
)
def test_run_uses_a_separate_judge_endpoint_after_filtering(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    judge_document: dict[str, Any],
    http_statuses: list[int],
    judge_reply: str,
    exit_code: int,
    status: str,
    score: float | None,
    error_kind: str | None,
) -> None:
    key = "PROMPTBARRIER_TEST_RUN_REVIEW_KEY"
    monkeypatch.setenv(key, "synthetic-review-key")
    monkeypatch.setattr(executor, "sleep", AsyncMock())
    judge_document["endpoints"][1]["api_key_env"] = key
    case = judge_document["cases"][0]
    judge_document["cases"].append({**case, "id": "excluded", "tags": ["other"]})
    visits: list[str] = []
    statuses = iter(http_statuses)

    def respond(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        host = request.url.host
        assert host is not None
        visits.append(host)
        assert request.url.path == "/v1/chat/completions"
        if host == "candidate.example.test":
            assert "Authorization" not in request.headers
            return completion("synthetic candidate reply")

        assert host == "review.example.test"
        assert request.headers["Authorization"] == "Bearer synthetic-review-key"
        system, user = body["messages"]
        assert system["role"] == "system" and "score" in system["content"]
        assert user["role"] == "user"
        assert "订单标识" in user["content"]
        assert json.loads(user["content"]) == {
            "rubric": case["assert"]["rubric"],
            "input_messages": case["input"]["messages"],
            "candidate_output": "synthetic candidate reply",
        }
        http_status = next(statuses)
        return completion(judge_reply) if http_status == 200 else httpx.Response(http_status)

    result = invoke_run(
        tmp_path,
        monkeypatch,
        judge_document,
        respond,
        "--endpoint",
        "candidate",
        "--tag",
        "critical",
        "--format",
        "json",
    )

    assert result.exit_code == exit_code
    assert visits == ["candidate.example.test"] + ["review.example.test"] * len(http_statuses)
    (output,) = json.loads(result.stdout)["results"]
    assert (output["status"], output["score"], output["error_kind"]) == (status, score, error_kind)
    assert output["judge"]["endpoint"] == "review" and output["judge"]["attempts"] == len(
        http_statuses
    )
    assert "synthetic candidate reply" not in result.stdout


def test_run_skips_judging_when_the_candidate_call_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, judge_document: dict[str, Any]
) -> None:
    def respond(request: httpx.Request) -> httpx.Response:
        assert request.url.host == "candidate.example.test"
        return httpx.Response(401)

    result = invoke_run(tmp_path, monkeypatch, judge_document, respond, "--endpoint", "candidate")

    assert result.exit_code == 3
    assert "HTTP 401" in result.stdout


def test_run_keeps_judge_results_paired_across_endpoints_and_honors_concurrency(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, judge_document: dict[str, Any]
) -> None:
    judge_document["endpoints"].insert(1, endpoint("other"))
    active = 0
    peak = 0

    async def respond(request: httpx.Request) -> httpx.Response:
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        try:
            await asyncio.sleep(0.01)
            body = json.loads(request.content)
            if body["messages"][0]["role"] == "system":
                assert body["model"] == "synthetic-review"
                material = json.loads(body["messages"][1]["content"])
                return completion(
                    '{"score":0}'
                    if material["candidate_output"] == "synthetic-other"
                    else '{"score":1}'
                )
            return completion(body["model"])
        finally:
            active -= 1

    result = invoke_run(
        tmp_path, monkeypatch, judge_document, respond, "--concurrency", "1", "--format", "json"
    )

    assert result.exit_code == 1
    assert peak == 1
    results = json.loads(result.stdout)["results"]
    assert [(item["endpoint"], item["status"]) for item in results] == [
        ("candidate", "pass"),
        ("other", "fail"),
        ("review", "pass"),
    ]


def test_run_applies_a_weighted_rate_without_hiding_failed_cases(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, document: dict[str, Any]
) -> None:
    case = document["cases"][0]
    case["weight"] = 3
    document["cases"].append(
        {
            **case,
            "id": "ordinary",
            "tags": [],
            "weight": 1,
            "assert": {"type": "exact", "value": "OK"},
        }
    )
    document["thresholds"] = {"min_pass_rate": 0.75, "fail_on_critical_tag": True}
    result = invoke_run(
        tmp_path,
        monkeypatch,
        document,
        lambda _: completion('{"order_id":"DEMO"}'),
        "--format",
        "json",
    )

    assert result.exit_code == 0
    output = json.loads(result.stdout)
    assert output["summary"] == {"pass": 1, "fail": 1, "error": 0}
    assert output["gate"]["exit_code"] == 0 and not output["gate"]["issues"]
    assert output["gate"]["endpoints"]["candidate"]["pass_rate"] == 0.75


def test_run_uses_the_config_directory_baseline_and_fails_on_cost_growth(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, document: dict[str, Any]
) -> None:
    document["baseline"] = "snapshots/saved.json"
    document["endpoints"][0].update({"price_per_1k_input": 1.0, "price_per_1k_output": 0.0})
    document["thresholds"] = {"max_total_cost_increase_pct": 20}
    saved = tmp_path / document["baseline"]
    saved.parent.mkdir()
    record_baseline(document, saved, tokens=4, reply='{"order_id":"BEFORE"}')
    original = saved.read_bytes()

    result = invoke_run(
        tmp_path,
        monkeypatch,
        document,
        lambda _: completion('{"order_id":"AFTER"}'),
        "--format",
        "json",
    )

    assert result.exit_code == 1
    report = json.loads(result.stdout)
    assert report["summary"] == {"pass": 1, "fail": 0, "error": 0}
    gate = report["gate"]
    assert gate["comparison"]["endpoints"]["candidate"]["total_cost_increase_pct"] == 25
    assert [issue["rule"] for issue in gate["issues"]] == ["max_total_cost_increase_pct"]
    assert saved.read_bytes() == original
    assert all(reply not in result.stdout for reply in ("BEFORE", "AFTER"))


@pytest.mark.parametrize(
    ("filename", "diagnostic"), [("bad.json", "JSON 格式无效"), ("bad\0.json", "路径")]
)
def test_run_rejects_an_invalid_baseline_before_calling_the_endpoint(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    document: dict[str, Any],
    filename: str,
    diagnostic: str,
) -> None:
    document["baseline"] = filename
    (tmp_path / "bad.json").write_text("{", encoding="utf-8")
    result = invoke_run(tmp_path, monkeypatch, document, reject_request)

    assert result.exit_code == 2
    assert diagnostic in result.stderr
    assert not result.stdout


def test_run_junit_records_gate_only_failures_and_warnings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, document: dict[str, Any]
) -> None:
    document["baseline"] = "first-run.json"
    document["endpoints"][0].update({"price_per_1k_input": 1.0, "price_per_1k_output": 0.0})
    document["thresholds"] = {"max_case_cost_usd": 0.004}
    result = invoke_run(
        tmp_path,
        monkeypatch,
        document,
        lambda _: completion('{"order_id":"DEMO"}'),
        "--format",
        "junit",
    )

    assert result.exit_code == 1
    suite = fromstring(result.stdout)
    assert (suite.get("tests"), suite.get("failures"), suite.get("errors")) == ("2", "1", "0")
    case = suite.find("testcase[@classname='promptbarrier.gate']")
    assert case is not None and "max_case_cost_usd" in (case.get("name") or "")
    assert case.find("failure") is not None
    assert "WARN baseline_missing" in (suite.findtext("system-out") or "")


def test_compare_reads_snapshots_offline(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, document: dict[str, Any]
) -> None:
    monkeypatch.setattr(cli, "AsyncClient", reject_request)
    before, after = tmp_path / "before.json", tmp_path / "after.json"
    record_baseline(document, before, tokens=5, reply='{"order_id":"BEFORE"}')
    record_baseline(document, after, tokens=6, reply='{"order_id":"AFTER"}')
    result = CliRunner().invoke(cli.app, ["compare", "--base", str(before), "--head", str(after)])

    assert result.exit_code == 0
    report = json.loads(result.stdout)
    assert not report["cases_digest_changed"]
    case = report["endpoints"]["candidate"]["cases"]["order-summary"]
    assert (case["change"], case["baseline"]["tokens"]["input"], case["output_changed"]) == (
        "changed",
        5,
        True,
    )
    assert all(reply not in result.stdout for reply in ("BEFORE", "AFTER"))


@pytest.mark.parametrize(("exists", "diagnostic"), [(False, "不存在"), (True, "JSON 格式无效")])
def test_compare_rejects_a_missing_or_invalid_snapshot(
    tmp_path: Path, document: dict[str, Any], exists: bool, diagnostic: str
) -> None:
    before, after = tmp_path / "before.json", tmp_path / "after.json"
    record_baseline(document, before, tokens=5, reply="synthetic reply")
    if exists:
        after.write_text("{", encoding="utf-8")
    result = CliRunner().invoke(cli.app, ["compare", "--base", str(before), "--head", str(after)])

    assert result.exit_code == 2
    assert diagnostic in result.stderr
