import json
import subprocess
import sys
from pathlib import Path
from xml.etree.ElementTree import fromstring

import httpx
import pytest
import yaml
from pydantic import JsonValue

from promptbarrier.assertions.tool_sequence import evaluate_tool_sequence
from promptbarrier.baseline.diff import evaluate_gate
from promptbarrier.baseline.store import build_baseline, cases_digest, output_digest
from promptbarrier.config import ConfigError, load_config
from promptbarrier.models import GateConfig, ToolCall, ToolSequenceAssertion
from promptbarrier.report import OutputFormat, render_results
from promptbarrier.runner.evaluation import evaluate

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"
AGENT_GATE = EXAMPLES / "agent-tools" / "gate.yaml"


def model_call(name: str, arguments: str, call_id: str) -> dict[str, object]:
    return {
        "id": call_id,
        "type": "function",
        "function": {"name": name, "arguments": arguments},
    }


@pytest.mark.asyncio
async def test_sends_mock_results_in_tool_call_order_and_sums_available_usage() -> None:
    config = load_config(AGENT_GATE)
    order_call = model_call("lookup_order", '{"order_id":"DEMO-101"}', "call_order")
    policy_call = model_call("lookup_policy", '{"channel":"online"}', "call_policy")
    batch = [order_call, policy_call]
    requests = []

    def respond(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)
        requests.append(payload)
        assert [item["function"]["name"] for item in payload["tools"]] == [
            "lookup_order",
            "lookup_policy",
        ]
        assert all("result" not in tool["function"] for tool in payload["tools"])
        if len(requests) == 1:
            assert [entry["role"] for entry in payload["messages"]] == ["system", "user"]
            message = {"content": None, "tool_calls": batch}
            usage = {"prompt_tokens": 10, "completion_tokens": 5}
        else:
            assistant, order, policy = payload["messages"][2:]
            assert assistant == {"role": "assistant", "content": None, "tool_calls": batch}
            assert order["role"] == policy["role"] == "tool"
            assert (order["tool_call_id"], policy["tool_call_id"]) == ("call_order", "call_policy")
            assert json.loads(order["content"]) == {
                "channel": "online",
                "delivery_status": "signed",
            }
            assert json.loads(policy["content"]) == {"policy": "7-day-return"}
            message = {"content": "synthetic reply", "tool_calls": None}
            usage = {"prompt_tokens": 30}
        return httpx.Response(200, json={"choices": [{"message": message}], "usage": usage})

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        (result,) = await evaluate(client, config)

    assert len(requests) == 2
    assert result.status == "pass"
    completion = result.execution.completion
    assert completion is not None and completion.text == "synthetic reply"
    assert completion.input_tokens == 40 and completion.output_tokens is None
    baseline = build_baseline(config, [result])
    reply_hash = baseline.endpoints["agent-mock"].cases["check-refund-policy"].output_digest
    assert baseline.endpoints["agent-mock"].cases["check-refund-policy"].tokens.input == 40
    second = completion.tool_calls[1].model_copy(update={"arguments": {"channel": "store"}})
    changed = output_digest(completion.text, tool_calls=(completion.tool_calls[0], second))
    assert reply_hash != changed


@pytest.mark.parametrize(
    ("actual_args", "passed"),
    [
        ({"items": [1, 2], "enabled": True}, True),
        ({"enabled": 1, "items": [1, 2]}, False),
        ({"enabled": True, "items": [2, 1]}, False),
        ({"enabled": True, "items": [1, 2], "extra": None}, False),
    ],
)
def test_sequence_uses_json_type_and_array_order(
    actual_args: dict[str, JsonValue], passed: bool
) -> None:
    expected = ToolCall(name="lookup", arguments={"enabled": True, "items": [1, 2]})
    assertion = ToolSequenceAssertion(type="tool_sequence", value=[expected])
    observed = ToolCall(name="lookup", arguments=actual_args)
    assert evaluate_tool_sequence(assertion, [observed]).passed is passed


def test_an_unexpected_call_fails_an_empty_sequence() -> None:
    assertion = ToolSequenceAssertion(type="tool_sequence", value=[])
    assert evaluate_tool_sequence(assertion, []).passed
    result = evaluate_tool_sequence(assertion, [ToolCall(name="lookup", arguments={})])
    assert not result.passed
    assert result.reason == "多出第 1 次工具调用 'lookup'"


@pytest.mark.parametrize(
    ("calls", "max_rounds", "reason", "requests"),
    [
        ([model_call("unknown", "{}", "call_1")], 2, "缺少 mock 工具定义", 1),
        ([model_call("lookup_order", '["synthetic-arg"]', "call_1")], 2, "有效的 JSON 对象", 1),
        ([model_call("lookup_order", '{"key":1,"key":2}', "call_1")], 2, "有效的 JSON 对象", 1),
        (
            [
                model_call("lookup_order", "{}", "call_1"),
                model_call("lookup_policy", "{}", "call_1"),
            ],
            2,
            "调用 ID 在本轮重复",
            1,
        ),
        ([model_call("lookup_order", "{}", "call_1")], 1, "超出工具调用轮数上限 1", 2),
        ([], 2, "缺少文本和工具调用", 1),
    ],
)
@pytest.mark.asyncio
async def test_invalid_agent_response_returns_execution_error(
    calls: list[dict[str, object]], max_rounds: int, reason: str, requests: int
) -> None:
    settings = yaml.safe_load(AGENT_GATE.read_text(encoding="utf-8"))
    settings["cases"][0]["input"]["agent"]["max_rounds"] = max_rounds
    config = GateConfig.model_validate(settings)
    sent = []

    def respond(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        return httpx.Response(
            200, json={"choices": [{"message": {"content": None, "tool_calls": calls}}]}
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        results = await evaluate(client, config)

    assert len(sent) == requests
    result = results[0]
    assert result.error is not None and result.error.kind == "response"
    gate = evaluate_gate(config, results, None)
    assert gate.exit_code == 3
    xml = fromstring(render_results(results, OutputFormat.JUNIT, gate=gate))
    error = xml.find("testcase/error")
    assert error is not None and error.text is not None
    assert reason in error.text
    assert "synthetic-arg" not in error.text


@pytest.mark.parametrize(
    ("update", "field"),
    [
        ({"agent": None}, "cases[0].input.agent"),
        ({"agent": {"tools": {}}}, "cases[0].input.agent.tools"),
        ({"agent": {"tools": {"bad.name": {"result": None}}}}, "cases[0].input.agent.tools"),
        (
            {"agent": {"tools": {"lookup_order": {"result": None}}}},
            "cases[0].assert.value[1].name",
        ),
        (
            {"agent": {"tools": {"lookup_order": {"result": {"value": float("nan")}}}}},
            "cases[0].input.agent.tools.lookup_order.result",
        ),
        (
            {"agent": {"tools": {"lookup_order": {"parameters": {"type": "number"}, "result": 0}}}},
            "cases[0].input.agent.tools.lookup_order.parameters",
        ),
    ],
)
def test_agent_config_reports_field_paths(
    tmp_path: Path, update: dict[str, object], field: str
) -> None:
    settings = yaml.safe_load(AGENT_GATE.read_text(encoding="utf-8"))
    settings["cases"][0]["input"].update(update)
    path = tmp_path / "gate.yaml"
    path.write_text(yaml.safe_dump(settings, allow_unicode=True), encoding="utf-8")
    with pytest.raises(ConfigError) as caught:
        load_config(path)
    assert field in str(caught.value)


def test_text_config_keeps_v011_case_fingerprint() -> None:
    config = load_config(EXAMPLES / "gate.yaml")
    assert cases_digest(config.cases) == (
        "sha256:e5f2a161e8a6040098b9969f51c7d75f2f3bfcdd0a08ad0d178f2849a3f41e7d"
    )


@pytest.mark.parametrize(
    ("scenario", "code", "details"),
    [
        ("correct", 0, None),
        ("missing", 1, "缺少第 2 次工具调用 'lookup_policy'"),
        ("wrong-order", 1, "第 1 次工具调用 期望 'lookup_order'，实际 'lookup_policy'"),
        ("changed-arguments", 1, "第 2 次工具调用 'lookup_policy' 的参数与预期不同"),
    ],
)
def test_agent_example_runs_cli_with_junit(scenario: str, code: int, details: str | None) -> None:
    script = AGENT_GATE.with_name("run_mock.py")
    result = subprocess.run(
        [sys.executable, str(script), "--scenario", scenario, "--format", "junit"],
        capture_output=True,
        encoding="utf-8",
        check=False,
        timeout=30,
    )
    assert result.returncode == code, result.stdout + result.stderr
    report = fromstring(result.stdout)
    assert report.attrib["errors"] == "0"
    assert report.findtext("testcase[@name='check-refund-policy']/failure") == details
    assert '"channel"' not in result.stdout
