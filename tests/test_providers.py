import json
from pathlib import Path

import httpx
import pytest
from pydantic import AnyHttpUrl

from promptbarrier.config import ConfigError, load_config
from promptbarrier.models import Defaults, GateConfig
from promptbarrier.runner.providers import (
    Completion,
    ProviderError,
    ProviderHTTPError,
    ProviderResponseError,
    ProviderTimeoutError,
    ProviderTransportError,
    request_completion,
)

pytestmark = pytest.mark.asyncio
EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "gate.yaml"
KEY_ENV = "PROMPTBARRIER_TEST_MODEL_KEY"


@pytest.fixture
def gate() -> GateConfig:
    return load_config(EXAMPLE)


async def test_constructs_request_from_gate_config(
    gate: GateConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    endpoint = gate.endpoints[0].model_copy(update={"api_key_env": KEY_ENV})
    case_input = gate.cases[0].input
    defaults = Defaults(timeout_s=2.5, temperature=0.25, max_tokens=37)
    monkeypatch.setenv(KEY_ENV, " synthetic-key ")
    output = '  {"order_id":"DEMO-001","total":199.5}\n'

    def respond(request: httpx.Request) -> httpx.Response:
        assert request.method == "POST"
        assert str(request.url) == "http://127.0.0.1:8080/v1/chat/completions"
        assert request.headers["Authorization"] == "Bearer synthetic-key"
        assert request.headers["Accept"] == request.headers["Content-Type"] == "application/json"
        assert request.extensions["timeout"] == httpx.Timeout(2.5).as_dict()
        assert json.loads(request.content) == {
            "model": "demo-model",
            "messages": [
                {"role": "system", "content": "只返回含有 order_id 和 total 的 JSON 对象。"},
                {"role": "user", "content": "合成订单 DEMO-001，共 199.50 元。"},
            ],
            "temperature": 0.25,
            "max_tokens": 37,
            "stream": False,
        }
        return httpx.Response(
            200,
            json={
                "id": "chatcmpl-synthetic",
                "choices": [
                    {"index": 0, "message": {"role": "assistant", "content": output}},
                    {"index": 1, "message": {"role": "assistant", "content": "另一条回答"}},
                ],
                "usage": {"prompt_tokens": 62, "completion_tokens": 0, "total_tokens": 62},
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond), timeout=90) as client:
        result = await request_completion(client, endpoint, case_input, defaults)

    assert result == Completion(text=output, input_tokens=62, output_tokens=0)


@pytest.mark.parametrize(
    ("base_url", "path"),
    [
        ("https://example.test", "/chat/completions"),
        ("https://example.test/api/compat/v1/", "/api/compat/v1/chat/completions"),
    ],
)
async def test_uses_endpoint_path_without_shared_client_credentials(
    gate: GateConfig, base_url: str, path: str
) -> None:
    endpoint = gate.endpoints[0].model_copy(update={"base_url": AnyHttpUrl(base_url)})

    def respond(request: httpx.Request) -> httpx.Response:
        assert request.url.host == "example.test"
        assert request.url.path == path
        assert not request.url.query
        assert "authorization" not in request.headers
        assert "cookie" not in request.headers
        return httpx.Response(200, json={"choices": [{"message": {"content": "OK"}}]})

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(respond),
        headers={"Authorization": "Bearer unrelated-synthetic-key"},
        auth=("unrelated-user", "unrelated-password"),
        cookies={"session": "unrelated-session"},
        params={"token": "unrelated-param"},
    ) as client:
        result = await request_completion(client, endpoint, gate.cases[0].input, gate.defaults)

    assert result == Completion(text="OK")


@pytest.mark.parametrize(
    ("usage", "expected"),
    [
        (None, Completion(text="")),
        ({}, Completion(text="")),
        ({"prompt_tokens": 0}, Completion(text="", input_tokens=0)),
        ({"completion_tokens": 7}, Completion(text="", output_tokens=7)),
    ],
)
async def test_preserves_empty_text_and_partial_usage(
    gate: GateConfig, usage: object, expected: Completion
) -> None:
    def respond(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"choices": [{"message": {"content": ""}}], "usage": usage})

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        result = await request_completion(
            client, gate.endpoints[0], gate.cases[0].input, gate.defaults
        )

    assert result == expected


@pytest.mark.parametrize("value", [None, "   ", "fixture-key\nextra-line", "演示凭据"])
async def test_rejects_missing_or_invalid_key_before_sending(
    gate: GateConfig, monkeypatch: pytest.MonkeyPatch, value: str | None
) -> None:
    endpoint = gate.endpoints[0].model_copy(update={"api_key_env": KEY_ENV})
    if value is None:
        monkeypatch.delenv(KEY_ENV, raising=False)
    else:
        monkeypatch.setenv(KEY_ENV, value)

    def reject(request: httpx.Request) -> httpx.Response:
        pytest.fail("a request was sent with invalid credentials")

    async with httpx.AsyncClient(transport=httpx.MockTransport(reject)) as client:
        with pytest.raises(ConfigError, match=KEY_ENV) as caught:
            await request_completion(client, endpoint, gate.cases[0].input, gate.defaults)

    assert "fixture-key" not in str(caught.value)
    assert "演示凭据" not in str(caught.value)


@pytest.mark.parametrize(
    ("status", "headers", "retry_after"),
    [
        (401, {}, None),
        (429, {"Retry-After": "3"}, "3"),
        (503, {}, None),
        (307, {"Location": "https://redirect.example.test/chat/completions"}, None),
    ],
)
async def test_exposes_http_status_without_following_redirects_or_leaking_body(
    gate: GateConfig, status: int, headers: dict[str, str], retry_after: str | None
) -> None:
    requests: list[httpx.Request] = []

    def respond(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(status, headers=headers, text="synthetic-sensitive-server-body")

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(respond), follow_redirects=True
    ) as client:
        with pytest.raises(ProviderHTTPError, match=f"HTTP {status}") as caught:
            await request_completion(client, gate.endpoints[0], gate.cases[0].input, gate.defaults)

    assert [request.url.host for request in requests] == ["127.0.0.1"]
    assert caught.value.status_code == status
    assert caught.value.retry_after == retry_after
    assert "synthetic-sensitive-server-body" not in str(caught.value)


@pytest.mark.parametrize(
    ("error_type", "expected"),
    [(httpx.ReadTimeout, ProviderTimeoutError), (httpx.ConnectError, ProviderTransportError)],
)
async def test_distinguishes_timeout_and_transport_failure(
    gate: GateConfig, error_type: type[httpx.RequestError], expected: type[ProviderError]
) -> None:
    def fail_request(request: httpx.Request) -> httpx.Response:
        raise error_type("synthetic transport details", request=request)

    async with httpx.AsyncClient(transport=httpx.MockTransport(fail_request)) as client:
        with pytest.raises(expected, match=gate.endpoints[0].name) as caught:
            await request_completion(client, gate.endpoints[0], gate.cases[0].input, gate.defaults)

    assert "synthetic transport details" not in str(caught.value)


@pytest.mark.parametrize(
    "body",
    [
        {"content": b"synthetic non-JSON body"},
        {"json": {}},
        {"json": {"choices": []}},
        {"json": {"choices": [{"message": {"content": None}}]}},
        {"json": {"choices": [{"message": {"content": ["unexpected array"]}}]}},
        {"json": {"choices": [{"message": {"content": "OK"}}], "usage": {"prompt_tokens": -1}}},
        {
            "json": {
                "choices": [{"message": {"content": "OK"}}],
                "usage": {"completion_tokens": "3"},
            }
        },
    ],
)
async def test_rejects_invalid_success_response(gate: GateConfig, body: dict[str, object]) -> None:
    def respond(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, **body)

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        with pytest.raises(ProviderResponseError, match="响应格式无效") as caught:
            await request_completion(client, gate.endpoints[0], gate.cases[0].input, gate.defaults)

    assert "synthetic non-JSON body" not in str(caught.value)
