import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import pytest
import yaml
from typer.testing import CliRunner, Result

from promptbarrier import cli
from promptbarrier.assertions import AssertionResult, evaluate_text
from promptbarrier.baseline.diff import evaluate_gate
from promptbarrier.baseline.store import cases_digest
from promptbarrier.config import ConfigError, load_config
from promptbarrier.models import Case, GateConfig, JsonSchemaAssertion, TextAssertion, assertions_of
from promptbarrier.runner.evaluation import (
    AssertionOutcome,
    CaseResult,
    evaluate,
    evaluation_error_code,
)
from promptbarrier.runner.executor import ExecutionError

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"


def endpoint(name: str, **extra: object) -> dict[str, object]:
    return {
        "name": name,
        "provider": "openai-compatible",
        "base_url": f"https://{name}.example.test/v1",
        "model": f"synthetic-{name}",
        **extra,
    }


def gate_document(
    assertion: object,
    *,
    case_extra: dict[str, object] | None = None,
    endpoints: list[dict[str, object]] | None = None,
    defaults: dict[str, object] | None = None,
    thresholds: dict[str, object] | None = None,
) -> dict[str, Any]:
    case: dict[str, object] = {
        "id": "case-1",
        "input": {"messages": [{"role": "user", "content": "OK"}]},
        "assert": assertion,
    }
    if case_extra:
        case.update(case_extra)
    document: dict[str, Any] = {
        "version": 1,
        "endpoints": endpoints or [endpoint("candidate")],
        "cases": [case],
    }
    if defaults is not None:
        document["defaults"] = defaults
    if thresholds is not None:
        document["thresholds"] = thresholds
    return document


def write_document(directory: Path, document: dict[str, Any]) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / "gate.yaml"
    path.write_text(yaml.safe_dump(document, allow_unicode=True), encoding="utf-8")
    return path


def completion(text: str, input_tokens: int = 5, output_tokens: int = 0) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "choices": [{"message": {"content": text}}],
            "usage": {"prompt_tokens": input_tokens, "completion_tokens": output_tokens},
        },
    )


def invoke_run(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    document: dict[str, Any],
    respond: Callable[[httpx.Request], httpx.Response],
    *args: str,
) -> Result:
    path = write_document(tmp_path, document)
    monkeypatch.setattr(
        cli,
        "AsyncClient",
        lambda: httpx.AsyncClient(transport=httpx.MockTransport(respond)),
    )
    return CliRunner().invoke(cli.app, ["run", "--config", str(path), *args])


async def evaluate_document(
    document: dict[str, Any],
    respond: Callable[[httpx.Request], httpx.Response],
    *,
    endpoint_names: list[str] | None = None,
) -> tuple[GateConfig, list[CaseResult]]:
    config = GateConfig.model_validate(document)
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        results = await evaluate(client, config, endpoint_names=endpoint_names)
    return config, results


@pytest.mark.parametrize(
    ("pattern", "output", "passed"),
    [
        pytest.param(r"DEMO-\d{3}", "编号 DEMO-123", False, id="matches-forbidden"),
        pytest.param(r"DEMO-\d{3}", "编号 OTHER", True, id="does-not-match"),
        pytest.param("OK", "ok", True, id="case-sensitive"),
        pytest.param("(?i)ok", "前缀OK后缀", False, id="inline-ignore-case"),
        pytest.param(r"(?m)^第二行$", "第一行\n第二行\n第三行", False, id="multiline-match"),
        pytest.param(r"(?m)^第二行$", "第一行/第二行/第三行", True, id="multiline-no-match"),
        pytest.param(r"^$", "", False, id="zero-width-empty-output"),
        pytest.param(r"\b", "word", False, id="zero-width-boundary-found"),
        pytest.param(r"\b", " ", True, id="zero-width-boundary-absent"),
        pytest.param("", "任意文本", False, id="empty-pattern-matches"),
        pytest.param(r"BAD", "xBADy", False, id="search-not-fullmatch"),
    ],
)
def test_not_regex_boundaries(pattern: str, output: str, passed: bool) -> None:
    result = evaluate_text(TextAssertion(type="not_regex", value=pattern), output)

    assert result.passed is passed
    assert result.reason == (None if passed else "回复匹配了禁止的正则表达式")


def test_single_assertion_and_ordered_list_load_without_extra_fields(tmp_path: Path) -> None:
    single_document = gate_document({"type": "exact", "value": "OK"})
    single = load_config(write_document(tmp_path / "single", single_document)).cases[0]

    assert isinstance(single.assertion, TextAssertion)
    assert not isinstance(single.assertion, list)
    assert single.model_dump(by_alias=True)["assert"] == {"type": "exact", "value": "OK"}
    assert set(single.model_dump(by_alias=True)) == {
        "id",
        "description",
        "tags",
        "weight",
        "samples",
        "input",
        "assert",
        "expect",
    }

    list_document = gate_document(
        [
            {"type": "exact", "value": "OK"},
            {"type": "not_regex", "value": "BAD"},
            {"type": "contains", "value": "O"},
        ]
    )
    multiple = load_config(write_document(tmp_path / "list", list_document)).cases[0]

    assert isinstance(multiple.assertion, list)
    assert [item.type for item in multiple.assertion] == ["exact", "not_regex", "contains"]
    assert [item.type for item in assertions_of(multiple)] == ["exact", "not_regex", "contains"]
    dumped_assert = multiple.model_dump(by_alias=True)["assert"]
    assert isinstance(dumped_assert, list)
    assert [item["type"] for item in dumped_assert] == ["exact", "not_regex", "contains"]

    one_item = Case.model_validate(gate_document([{"type": "exact", "value": "OK"}])["cases"][0])
    assert isinstance(one_item.assertion, list)
    assert len(one_item.assertion) == 1


def test_empty_assertion_list_is_rejected(tmp_path: Path) -> None:
    with pytest.raises(ConfigError) as caught:
        load_config(write_document(tmp_path, gate_document([])))

    assert "  cases[0].assert:" in str(caught.value)


@pytest.mark.parametrize(
    ("assertion", "expected_path", "message"),
    [
        (
            [{"type": "exact", "value": "OK"}, {"type": "exact", "value": 42}],
            "cases[0].assert[1].value",
            "valid string",
        ),
        (
            [{"type": "regex", "value": "["}],
            "cases[0].assert[0].value",
            "无效的 Python 正则表达式",
        ),
        (
            [{"type": "not_regex", "value": "["}],
            "cases[0].assert[0].value",
            "无效的 Python 正则表达式",
        ),
        (
            [
                {"type": "exact", "value": "OK"},
                {"type": "json_schema", "json_schema": {"type": "unrecognized"}},
            ],
            "cases[0].assert[1].json_schema.type",
            "无效的 JSON Schema 定义",
        ),
        (
            [{"type": "exact", "value": "OK"}, {"type": "unknown"}],
            "cases[0].assert[1].type",
            "请填写有效的断言类型",
        ),
    ],
)
def test_list_assertion_errors_report_precise_yaml_paths(
    tmp_path: Path, assertion: object, expected_path: str, message: str
) -> None:
    with pytest.raises(ConfigError) as caught:
        load_config(write_document(tmp_path, gate_document(assertion)))

    text = str(caught.value)
    assert f"  {expected_path}:" in text
    assert message in text
    assert "tagged-union[" not in text
    assert "list[" not in text


def test_list_item_not_object_reports_item_path_only(tmp_path: Path) -> None:
    document = gate_document([{"type": "exact", "value": "OK"}, "not-an-object"])

    with pytest.raises(ConfigError) as caught:
        load_config(write_document(tmp_path, document))

    lines = str(caught.value).splitlines()
    assert any(line.startswith("  cases[0].assert[1]:") for line in lines)
    assert not any(line.startswith("  cases[0].assert:") for line in lines)


@pytest.mark.parametrize(
    ("assertion", "expected_path", "message"),
    [
        (
            [{"type": "exact", "value": "OK"}],
            "cases[0].expect",
            "断言列表只支持 expect: pass",
        ),
        (
            [
                {
                    "type": "llm_judge",
                    "endpoint": "review",
                    "rubric": "第一个评审",
                    "min_score": 0.8,
                },
                {
                    "type": "llm_judge",
                    "endpoint": "review",
                    "rubric": "第二个评审",
                    "min_score": 0.8,
                },
            ],
            "cases[0].assert[1]",
            "最多配置一个 llm_judge 断言",
        ),
        (
            [
                {"type": "exact", "value": "OK"},
                {
                    "type": "llm_judge",
                    "endpoint": "undeclared",
                    "rubric": "评审",
                    "min_score": 0.8,
                },
            ],
            "cases[0].assert[1].endpoint",
            "评审端点未在 endpoints 中声明",
        ),
    ],
)
def test_assertion_list_rejects_negative_expectation_and_invalid_judge_rules(
    tmp_path: Path, assertion: object, expected_path: str, message: str
) -> None:
    document = gate_document(
        assertion,
        case_extra={"expect": "fail"} if expected_path == "cases[0].expect" else None,
        endpoints=[endpoint("candidate"), endpoint("review")],
    )

    with pytest.raises(ConfigError) as caught:
        load_config(write_document(tmp_path, document))

    text = str(caught.value)
    assert f"  {expected_path}:" in text
    assert message in text


def test_single_assertion_expect_fail_and_error_paths_stay_compatible(tmp_path: Path) -> None:
    negative = load_config(
        write_document(
            tmp_path / "negative",
            gate_document({"type": "exact", "value": "OK"}, case_extra={"expect": "fail"}),
        )
    ).cases[0]
    assert isinstance(negative.assertion, TextAssertion)
    assert negative.expect == "fail"

    with pytest.raises(ConfigError) as caught:
        load_config(
            write_document(
                tmp_path / "single-error",
                gate_document(
                    {"type": "tool_sequence", "value": [{"name": "missing", "arguments": {}}]},
                    case_extra={
                        "input": {
                            "messages": [{"role": "user", "content": "OK"}],
                            "agent": {"tools": {"lookup": {"result": {}}}},
                        }
                    },
                ),
            )
        )
    assert "  cases[0].assert.value[0].name:" in str(caught.value)

    with pytest.raises(ConfigError) as caught:
        load_config(
            write_document(
                tmp_path / "single-endpoint",
                gate_document(
                    {
                        "type": "llm_judge",
                        "endpoint": "undeclared",
                        "rubric": "评审",
                        "min_score": 0.8,
                    }
                ),
            )
        )
    assert "  cases[0].assert.endpoint:" in str(caught.value)


def test_list_tool_sequence_reports_nested_path(tmp_path: Path) -> None:
    document = gate_document(
        [
            {"type": "exact", "value": "OK"},
            {"type": "tool_sequence", "value": [{"name": "missing", "arguments": {}}]},
        ],
        case_extra={
            "input": {
                "messages": [{"role": "user", "content": "OK"}],
                "agent": {"tools": {"lookup": {"result": {}}}},
            }
        },
    )

    with pytest.raises(ConfigError) as caught:
        load_config(write_document(tmp_path, document))

    assert "  cases[0].assert[1].value[0].name:" in str(caught.value)


def test_existing_example_fingerprint_and_single_assertion_shape_remain_compatible() -> None:
    config = load_config(EXAMPLES / "gate.yaml")

    assert cases_digest(config.cases) == (
        "sha256:e5f2a161e8a6040098b9969f51c7d75f2f3bfcdd0a08ad0d178f2849a3f41e7d"
    )
    first = config.cases[0]
    assert isinstance(first.assertion, JsonSchemaAssertion)
    dumped = first.model_dump(by_alias=True)
    assert isinstance(dumped["assert"], dict)
    assert dumped["assert"]["type"] == "json_schema"
    assert "assertions" not in dumped


@pytest.mark.asyncio
async def test_multiple_deterministic_assertions_all_pass() -> None:
    document = gate_document(
        [
            {"type": "contains", "value": "DEMO-001"},
            {"type": "not_contains", "value": "SECRET"},
            {"type": "regex", "value": r'"order_id"\s*:'},
            {"type": "not_regex", "value": r"(?i)secret"},
            {
                "type": "json_schema",
                "json_schema": {
                    "type": "object",
                    "required": ["order_id"],
                    "properties": {"order_id": {"type": "string"}},
                },
            },
        ]
    )

    config, results = await evaluate_document(
        document, lambda _: completion('{"order_id":"DEMO-001"}')
    )

    (result,) = results
    assert result.status == "pass"
    assert result.assertion == AssertionResult(True)
    assert result.samples[0].reason is None
    assert result.samples[0].assertion_results == (
        AssertionOutcome(0, "contains", True),
        AssertionOutcome(1, "not_contains", True),
        AssertionOutcome(2, "regex", True),
        AssertionOutcome(3, "not_regex", True),
        AssertionOutcome(4, "json_schema", True),
    )
    assert evaluate_gate(config, results).exit_code == 0


@pytest.mark.asyncio
async def test_one_failed_assertion_preserves_later_results_and_reason_order() -> None:
    document = gate_document(
        [
            {"type": "exact", "value": "OK"},
            {"type": "not_regex", "value": "BAD"},
            {
                "type": "json_schema",
                "json_schema": {"type": "object", "required": ["order_id"]},
            },
        ]
    )

    config, results = await evaluate_document(document, lambda _: completion("{}"))

    (result,) = results
    sample = result.samples[0]
    assert result.status == "fail"
    assert sample.assertion_results == (
        AssertionOutcome(0, "exact", False, "回复与期望文本不完全一致"),
        AssertionOutcome(1, "not_regex", True),
        AssertionOutcome(
            2,
            "json_schema",
            False,
            "回复在 $ 未满足 JSON Schema 的 required 约束",
        ),
    )
    assert sample.assertion == AssertionResult(
        False,
        "断言 1（exact）：回复与期望文本不完全一致；"
        "断言 3（json_schema）：回复在 $ 未满足 JSON Schema 的 required 约束",
    )
    assert result.reason == sample.assertion.reason
    assert evaluate_gate(config, results).exit_code == 1


@pytest.mark.asyncio
async def test_deterministic_and_judge_assertions_share_one_review_request() -> None:
    document = gate_document(
        [
            {"type": "exact", "value": "OK"},
            {
                "type": "llm_judge",
                "endpoint": "review",
                "rubric": "确认回答",
                "min_score": 0.8,
            },
            {"type": "not_regex", "value": "BAD"},
        ],
        endpoints=[endpoint("candidate"), endpoint("review")],
    )
    visits: list[str] = []

    def respond(request: httpx.Request) -> httpx.Response:
        assert request.url.host is not None
        visits.append(request.url.host)
        if request.url.host == "review.example.test":
            material = json.loads(json.loads(request.content)["messages"][1]["content"])
            assert material["candidate_output"] == "OK"
            return completion('{"score":0.9}')
        return completion("OK")

    config, results = await evaluate_document(document, respond, endpoint_names=["candidate"])

    (result,) = results
    sample = result.samples[0]
    assert visits == ["candidate.example.test", "review.example.test"]
    assert result.status == "pass"
    assert result.assertion == AssertionResult(True, score=0.9)
    assert sample.judge is not None and sample.judge.endpoint_name == "review"
    assert sample.assertion_results == (
        AssertionOutcome(0, "exact", True),
        AssertionOutcome(1, "llm_judge", True, None, 0.9),
        AssertionOutcome(2, "not_regex", True),
    )
    assert evaluate_gate(config, results, endpoint_names=["candidate"]).exit_code == 0


@pytest.mark.asyncio
async def test_deterministic_failure_still_runs_judge_and_keeps_its_score() -> None:
    document = gate_document(
        [
            {"type": "exact", "value": "OK"},
            {
                "type": "llm_judge",
                "endpoint": "review",
                "rubric": "确认回答",
                "min_score": 0.8,
            },
        ],
        endpoints=[endpoint("candidate"), endpoint("review")],
    )
    visits: list[str] = []

    def respond(request: httpx.Request) -> httpx.Response:
        assert request.url.host is not None
        visits.append(request.url.host)
        if request.url.host == "review.example.test":
            return completion('{"score":0.9}')
        return completion("NO")

    config, results = await evaluate_document(document, respond, endpoint_names=["candidate"])

    (result,) = results
    sample = result.samples[0]
    assert visits.count("review.example.test") == 1
    assert result.status == "fail"
    assert sample.judge is not None
    assert sample.assertion_results == (
        AssertionOutcome(0, "exact", False, "回复与期望文本不完全一致"),
        AssertionOutcome(1, "llm_judge", True, None, 0.9),
    )
    assert sample.assertion == AssertionResult(
        False,
        "断言 1（exact）：回复与期望文本不完全一致",
        score=0.9,
    )
    assert evaluate_gate(config, results, endpoint_names=["candidate"]).exit_code == 1


@pytest.mark.asyncio
async def test_judge_failure_keeps_ordered_reason_and_score_in_multi_assertions() -> None:
    document = gate_document(
        [
            {"type": "exact", "value": "OK"},
            {
                "type": "llm_judge",
                "endpoint": "review",
                "rubric": "确认回答",
                "min_score": 0.8,
            },
            {"type": "not_regex", "value": "BAD"},
        ],
        endpoints=[endpoint("candidate"), endpoint("review")],
    )

    def respond(request: httpx.Request) -> httpx.Response:
        if request.url.host == "review.example.test":
            return completion('{"score":0.5}')
        return completion("OK")

    config, results = await evaluate_document(document, respond, endpoint_names=["candidate"])

    (result,) = results
    sample = result.samples[0]
    assert result.status == "fail"
    assert sample.assertion_results == (
        AssertionOutcome(0, "exact", True),
        AssertionOutcome(
            1,
            "llm_judge",
            False,
            "评审得分 0.5 低于最低分 0.8",
            0.5,
        ),
        AssertionOutcome(2, "not_regex", True),
    )
    assert sample.assertion == AssertionResult(
        False,
        "断言 2（llm_judge）：评审得分 0.5 低于最低分 0.8",
        score=0.5,
    )
    assert evaluate_gate(config, results, endpoint_names=["candidate"]).exit_code == 1


@pytest.mark.asyncio
async def test_candidate_error_skips_judge_request_for_multi_assertions() -> None:
    document = gate_document(
        [
            {"type": "exact", "value": "OK"},
            {
                "type": "llm_judge",
                "endpoint": "review",
                "rubric": "确认回答",
                "min_score": 0.8,
            },
        ],
        endpoints=[endpoint("candidate"), endpoint("review")],
    )
    visits: list[str] = []

    def respond(request: httpx.Request) -> httpx.Response:
        assert request.url.host is not None
        visits.append(request.url.host)
        return httpx.Response(403)

    config, results = await evaluate_document(document, respond, endpoint_names=["candidate"])

    (result,) = results
    assert visits == ["candidate.example.test"]
    assert result.status == "error"
    assert result.error is not None and result.error.kind == "http"
    assert result.samples[0].judge is None
    assert result.samples[0].assertion_results == ()
    assert evaluation_error_code(results) == 3
    assert evaluate_gate(config, results, endpoint_names=["candidate"]).exit_code == 3


@pytest.mark.asyncio
async def test_judge_response_error_preserves_other_results_and_returns_three() -> None:
    document = gate_document(
        [
            {"type": "exact", "value": "OK"},
            {
                "type": "llm_judge",
                "endpoint": "review",
                "rubric": "确认回答",
                "min_score": 0.8,
            },
            {"type": "not_regex", "value": "BAD"},
        ],
        endpoints=[endpoint("candidate"), endpoint("review")],
    )

    def respond(request: httpx.Request) -> httpx.Response:
        if request.url.host == "review.example.test":
            return completion("not-json")
        return completion("NO")

    config, results = await evaluate_document(document, respond, endpoint_names=["candidate"])

    (result,) = results
    sample = result.samples[0]
    assert result.status == "error"
    assert sample.error is not None and sample.error.kind == "response"
    assert sample.assertion is None
    response_message = "评审端点 review 须返回 JSON 对象，score 为 0 到 1 的数值"
    assert sample.assertion_results == (
        AssertionOutcome(0, "exact", False, "回复与期望文本不完全一致"),
        AssertionOutcome(
            1,
            "llm_judge",
            False,
            response_message,
            error=ExecutionError("response", response_message),
        ),
        AssertionOutcome(2, "not_regex", True),
    )
    assert evaluation_error_code(results) == 3
    assert evaluate_gate(config, results, endpoint_names=["candidate"]).exit_code == 3


@pytest.mark.asyncio
async def test_schema_config_error_takes_priority_and_preserves_other_results() -> None:
    document = gate_document(
        [
            {"type": "contains", "value": "OK"},
            {
                "type": "json_schema",
                "json_schema": {"$ref": "#/$defs/missing"},
            },
            {
                "type": "llm_judge",
                "endpoint": "review",
                "rubric": "确认回答",
                "min_score": 0.8,
            },
            {"type": "not_regex", "value": "BAD"},
        ],
        endpoints=[endpoint("candidate"), endpoint("review")],
    )

    def respond(request: httpx.Request) -> httpx.Response:
        if request.url.host == "review.example.test":
            return httpx.Response(403)
        return completion('"OK"')

    config, results = await evaluate_document(document, respond, endpoint_names=["candidate"])

    (result,) = results
    sample = result.samples[0]
    assert result.status == "error"
    assert sample.error is not None and sample.error.kind == "config"
    config_message = "JSON Schema 引用无法在本地解析"
    http_message = "端点 review 返回 HTTP 403"
    assert sample.assertion_results == (
        AssertionOutcome(0, "contains", True),
        AssertionOutcome(
            1,
            "json_schema",
            False,
            config_message,
            error=ExecutionError("config", config_message),
        ),
        AssertionOutcome(
            2,
            "llm_judge",
            False,
            http_message,
            error=ExecutionError("http", http_message, 403),
        ),
        AssertionOutcome(3, "not_regex", True),
    )
    assert evaluation_error_code(results) == 2
    assert evaluate_gate(config, results, endpoint_names=["candidate"]).exit_code == 2


def test_multi_assertion_runtime_errors_return_expected_cli_exit_codes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    judge_document = gate_document(
        [
            {"type": "exact", "value": "OK"},
            {
                "type": "llm_judge",
                "endpoint": "review",
                "rubric": "确认回答",
                "min_score": 0.8,
            },
            {"type": "not_regex", "value": "BAD"},
        ],
        endpoints=[endpoint("candidate"), endpoint("review")],
    )

    def respond_judge(request: httpx.Request) -> httpx.Response:
        if request.url.host == "review.example.test":
            return completion("not-json")
        return completion("NO")

    judge_result = invoke_run(
        tmp_path / "judge",
        monkeypatch,
        judge_document,
        respond_judge,
        "--endpoint",
        "candidate",
        "--format",
        "json",
    )
    assert judge_result.exit_code == 3
    judge_report = json.loads(judge_result.stdout)
    assert judge_report["results"][0]["error_kind"] == "response"
    assert judge_report["gate"]["exit_code"] == 3

    schema_document = gate_document(
        [
            {"type": "contains", "value": "OK"},
            {"type": "json_schema", "json_schema": {"$ref": "#/$defs/missing"}},
            {"type": "not_regex", "value": "BAD"},
        ]
    )
    schema_result = invoke_run(
        tmp_path / "schema",
        monkeypatch,
        schema_document,
        lambda _: completion('"OK"'),
        "--format",
        "json",
    )
    assert schema_result.exit_code == 2
    schema_report = json.loads(schema_result.stdout)
    assert schema_report["results"][0]["error_kind"] == "config"
    assert schema_report["gate"]["exit_code"] == 2


@pytest.mark.asyncio
async def test_agent_tool_sequence_combines_with_text_assertions() -> None:
    document = gate_document(
        [
            {
                "type": "tool_sequence",
                "value": [{"name": "lookup_order", "arguments": {"order_id": "DEMO-101"}}],
            },
            {"type": "contains", "value": "OK"},
            {"type": "not_regex", "value": "BAD"},
        ],
        case_extra={
            "input": {
                "messages": [{"role": "user", "content": "请查询合成订单"}],
                "agent": {
                    "tools": {
                        "lookup_order": {
                            "description": "查询订单",
                            "result": {"status": "paid"},
                        }
                    }
                },
            }
        },
    )
    calls = 0

    def respond(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(
                200,
                json={
                    "choices": [
                        {
                            "message": {
                                "content": None,
                                "tool_calls": [
                                    {
                                        "id": "call_1",
                                        "type": "function",
                                        "function": {
                                            "name": "lookup_order",
                                            "arguments": '{"order_id":"DEMO-101"}',
                                        },
                                    }
                                ],
                            }
                        }
                    ],
                    "usage": {"prompt_tokens": 5, "completion_tokens": 1},
                },
            )
        return completion("OK")

    config, results = await evaluate_document(document, respond)

    (result,) = results
    assert calls == 2
    assert result.status == "pass"
    assert result.samples[0].assertion_results == (
        AssertionOutcome(0, "tool_sequence", True),
        AssertionOutcome(1, "contains", True),
        AssertionOutcome(2, "not_regex", True),
    )
    assert evaluate_gate(config, results).exit_code == 0


@pytest.mark.parametrize(
    ("tags", "exit_code", "pass_rate", "rule"),
    [
        ([], 0, 1.0, None),
        (["critical"], 1, 0.0, "fail_on_critical_tag"),
    ],
)
def test_multi_assertions_work_with_sampling_and_critical_gate(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    tags: list[str],
    exit_code: int,
    pass_rate: float,
    rule: str | None,
) -> None:
    document = gate_document(
        [
            {"type": "exact", "value": "OK"},
            {"type": "not_regex", "value": "BAD"},
        ],
        case_extra={"tags": tags},
        defaults={"concurrency": 1, "samples": 3},
        thresholds={
            "min_pass_rate": 0,
            "min_sample_pass_rate": 0.67,
            "fail_on_critical_tag": True,
        },
    )
    replies = iter(["OK", "BAD", "OK"])

    result = invoke_run(
        tmp_path,
        monkeypatch,
        document,
        lambda _: completion(next(replies)),
        "--format",
        "json",
    )

    assert result.exit_code == exit_code
    report = json.loads(result.stdout)
    case_result = report["results"][0]
    assert case_result["status"] == "flaky"
    assert (case_result["sample_count"], case_result["passed_samples"]) == (3, 2)
    assert "断言 1（exact）" in case_result["reason"]
    assert "断言 2（not_regex）" in case_result["reason"]
    assert report["gate"]["endpoints"]["candidate"]["pass_rate"] == pass_rate
    issues = report["gate"]["issues"]
    if rule is None:
        assert issues == []
    else:
        assert rule in {issue["rule"] for issue in issues}
