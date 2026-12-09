import asyncio
import json
from datetime import UTC, datetime
from unittest.mock import AsyncMock, Mock

import httpx
import pytest

from promptbarrier.models import GateConfig
from promptbarrier.runner import executor
from promptbarrier.runner.providers import Completion

pytestmark = pytest.mark.asyncio


def make_gate(
    case_count: int = 1,
    endpoint_count: int = 1,
    *,
    concurrency: int = 8,
    timeout_s: float = 30.0,
) -> GateConfig:
    return GateConfig.model_validate(
        {
            "version": 1,
            "defaults": {"concurrency": concurrency, "timeout_s": timeout_s},
            "endpoints": [
                {
                    "name": f"endpoint-{index}",
                    "provider": "openai-compatible",
                    "base_url": f"https://endpoint-{index}.example.test/v1",
                    "model": f"synthetic-model-{index}",
                }
                for index in range(endpoint_count)
            ],
            "cases": [
                {
                    "id": f"case-{index}",
                    "input": {"messages": [{"role": "user", "content": f"case-{index}"}]},
                    "assert": {"type": "contains", "value": f"case-{index}"},
                }
                for index in range(case_count)
            ],
        }
    )


def completion_response(text: str) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "choices": [{"message": {"content": text}}],
            "usage": {"prompt_tokens": 7, "completion_tokens": 0},
        },
    )


async def test_executes_twenty_cases_across_three_endpoints() -> None:
    gate = make_gate(case_count=20, endpoint_count=3)
    in_flight = 0
    peak = 0
    requests = 0

    async def respond(request: httpx.Request) -> httpx.Response:
        nonlocal in_flight, peak, requests
        requests += 1
        in_flight += 1
        peak = max(peak, in_flight)
        try:
            await asyncio.sleep(0.5)
            body = json.loads(request.content)
            assert request.url.path == "/v1/chat/completions"
            return completion_response(f"{request.url.host}:{body['messages'][0]['content']}")
        finally:
            in_flight -= 1

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        async with asyncio.timeout(90):
            results = await executor.execute(client, gate)

    assert requests == len(results) == 60
    assert peak == gate.defaults.concurrency == 8
    assert all(result.status == "ok" and result.attempts == 1 for result in results)
    assert all(result.latency_ms > 0 for result in results)
    assert [(result.endpoint_name, result.case_id, result.completion) for result in results] == [
        (endpoint.name, case.id, Completion(f"{endpoint.base_url.host}:{case.id}", 7, 0))
        for endpoint in gate.endpoints
        for case in gate.cases
    ]


@pytest.mark.parametrize(
    ("retry_after", "first_delay"),
    [
        ("2", 2.0),
        ("30", 30.0),
        ("Tue, 08 Dec 2026 12:00:03 GMT", 3.0),
        ("Tue Dec  8 12:00:03 2026", 3.0),
        ("Tue, 08 Dec 2026 11:59:59 GMT", 0.5),
        ("malformed", 0.5),
    ],
)
async def test_retries_429_and_503_using_exponential_backoff_and_retry_after(
    monkeypatch: pytest.MonkeyPatch, retry_after: str, first_delay: float
) -> None:
    sleep = AsyncMock()
    clock = Mock(wraps=datetime)
    clock.now.return_value = datetime(2026, 12, 8, 12, tzinfo=UTC)
    monkeypatch.setattr(executor, "sleep", sleep)
    monkeypatch.setattr(executor, "datetime", clock)
    responses = iter(
        [
            httpx.Response(429, headers={"Retry-After": retry_after}),
            httpx.Response(503),
            completion_response("recovered"),
        ]
    )

    def respond(request: httpx.Request) -> httpx.Response:
        return next(responses)

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        (result,) = await executor.execute(client, make_gate())

    assert result.status == "ok"
    assert result.completion == Completion("recovered", 7, 0)
    assert result.attempts == 3
    assert [call.args[0] for call in sleep.await_args_list] == [first_delay, 1.0]


async def test_retry_wait_releases_the_shared_concurrency_slot(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    second_case_sent = asyncio.Event()
    order: list[str] = []

    async def wait_for_second_case(delay: float) -> None:
        assert delay == 0.5
        await second_case_sent.wait()

    def respond(request: httpx.Request) -> httpx.Response:
        case_id = json.loads(request.content)["messages"][0]["content"]
        order.append(case_id)
        if len(order) == 1:
            return httpx.Response(429)
        if case_id == "case-1":
            second_case_sent.set()
        return completion_response(case_id)

    monkeypatch.setattr(executor, "sleep", wait_for_second_case)
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        async with asyncio.timeout(3):
            first, second = await executor.execute(client, make_gate(case_count=2, concurrency=1))

    assert order == ["case-0", "case-1", "case-0"]
    assert (first.case_id, first.attempts, first.status) == ("case-0", 2, "ok")
    assert (second.case_id, second.attempts, second.status) == ("case-1", 1, "ok")


async def test_each_attempt_times_out_and_returns_an_execution_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sleep = AsyncMock()
    cancelled = 0
    monkeypatch.setattr(executor, "sleep", sleep)

    async def respond(request: httpx.Request) -> httpx.Response:
        nonlocal cancelled
        try:
            await asyncio.Event().wait()
        finally:
            cancelled += 1
        return completion_response("unexpected completion")

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        async with asyncio.timeout(3):
            (result,) = await executor.execute(client, make_gate(timeout_s=0.03))

    assert result.status == "error"
    assert result.completion is None
    assert result.attempts == cancelled == 3
    assert result.error is not None and result.error.kind == "timeout"
    assert result.latency_ms > 0
    assert [call.args[0] for call in sleep.await_args_list] == [0.5, 1.0]


@pytest.mark.parametrize(
    ("exception", "kind"), [(httpx.ReadTimeout, "timeout"), (httpx.ConnectError, "transport")]
)
async def test_classifies_retryable_provider_exceptions(
    monkeypatch: pytest.MonkeyPatch, exception: type[httpx.RequestError], kind: str
) -> None:
    sleep = AsyncMock()
    monkeypatch.setattr(executor, "sleep", sleep)

    def respond(request: httpx.Request) -> httpx.Response:
        raise exception("synthetic private network detail", request=request)

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        (result,) = await executor.execute(client, make_gate())

    assert result.status == "error" and result.attempts == 3
    assert result.error is not None and result.error.kind == kind
    assert "synthetic private network detail" not in result.error.message
    assert sleep.await_count == 2


@pytest.mark.parametrize(
    ("status", "headers", "kind", "attempts"),
    [
        (200, {}, "response", 1),
        (307, {"Location": "https://redirect.example.test"}, "http", 1),
        (401, {}, "http", 1),
        (408, {}, "http", 3),
        (429, {"Retry-After": "31"}, "http", 1),
        (503, {}, "http", 3),
    ],
)
async def test_returns_final_http_or_response_error_with_attempt_count(
    monkeypatch: pytest.MonkeyPatch, status: int, headers: dict[str, str], kind: str, attempts: int
) -> None:
    sleep = AsyncMock()
    monkeypatch.setattr(executor, "sleep", sleep)
    requests = 0

    def respond(request: httpx.Request) -> httpx.Response:
        nonlocal requests
        requests += 1
        return httpx.Response(status, headers=headers, text="synthetic private response body")

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        (result,) = await executor.execute(client, make_gate())

    assert result.status == "error" and result.attempts == requests == attempts
    assert result.error is not None and result.error.kind == kind
    assert result.error.http_status == (status if kind == "http" else None)
    assert "synthetic private response body" not in result.error.message
    assert sleep.await_count == attempts - 1


async def test_missing_credentials_do_not_abort_other_endpoints(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gate = make_gate(endpoint_count=2)
    key_env = "PROMPTBARRIER_EXECUTOR_TEST_MISSING_KEY"
    monkeypatch.delenv(key_env, raising=False)
    gate.endpoints[0] = gate.endpoints[0].model_copy(update={"api_key_env": key_env})

    def respond(request: httpx.Request) -> httpx.Response:
        assert request.url.host == "endpoint-1.example.test"
        return completion_response("healthy endpoint")

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        missing_key, healthy = await executor.execute(client, gate)

    assert missing_key.status == "error" and missing_key.attempts == 1
    assert missing_key.error is not None and missing_key.error.kind == "config"
    assert key_env in missing_key.error.message
    assert healthy.status == "ok" and healthy.completion == Completion("healthy endpoint", 7, 0)


async def test_cancelling_the_batch_cancels_active_requests_and_queued_cases() -> None:
    started = asyncio.Event()
    finished = asyncio.Event()
    cases_started: list[str] = []

    async def respond(request: httpx.Request) -> httpx.Response:
        cases_started.append(json.loads(request.content)["messages"][0]["content"])
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            finished.set()
        return completion_response("unexpected completion")

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        task = asyncio.create_task(executor.execute(client, make_gate(case_count=2, concurrency=1)))
        try:
            await asyncio.wait_for(started.wait(), timeout=3)
        finally:
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task

    assert finished.is_set()
    assert cases_started == ["case-0"]
