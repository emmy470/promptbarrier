"""Execute configured cases across endpoints with bounded HTTP concurrency."""

from asyncio import Semaphore, TaskGroup, sleep, timeout
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from time import perf_counter
from typing import Literal

import httpx

from promptbarrier.config import ConfigError
from promptbarrier.models import CaseInput, Defaults, Endpoint, GateConfig
from promptbarrier.runner.providers import (
    Completion,
    ProviderHTTPError,
    ProviderResponseError,
    ProviderTimeoutError,
    ProviderTransportError,
    request_completion,
)
from promptbarrier.sampling import effective_samples

_MAX_ATTEMPTS = 3
_INITIAL_BACKOFF_S = 0.5
_MAX_RETRY_DELAY_S = 30.0


@dataclass(frozen=True, slots=True)
class CompletionRequest:
    endpoint: Endpoint
    case_id: str
    input: CaseInput
    sample: int = 0


@dataclass(frozen=True, slots=True)
class ExecutionError:
    kind: Literal["config", "http", "response", "timeout", "transport"]
    message: str
    http_status: int | None = None


@dataclass(frozen=True, slots=True)
class ExecutionResult:
    case_id: str
    endpoint_name: str
    attempts: int
    latency_ms: float
    completion: Completion | None
    error: ExecutionError | None
    sample: int = 0

    @property
    def status(self) -> Literal["ok", "error"]:
        return "error" if self.error is not None else "ok"


async def execute(client: httpx.AsyncClient, config: GateConfig) -> list[ExecutionResult]:
    """Run every endpoint/case pair and return results in configuration order."""
    requests = (
        CompletionRequest(endpoint, case.id, case.input, sample)
        for endpoint in config.endpoints
        for case in config.cases
        for sample in range(effective_samples(config.defaults, case))
    )
    return await execute_requests(client, config.defaults, requests)


async def execute_requests(
    client: httpx.AsyncClient, defaults: Defaults, requests: Iterable[CompletionRequest]
) -> list[ExecutionResult]:
    """Run the given requests with a shared concurrency limit and stable result order."""
    semaphore = Semaphore(defaults.concurrency)
    async with TaskGroup() as group:
        tasks = [
            group.create_task(_execute_request(client, request, defaults, semaphore))
            for request in requests
        ]
    return [task.result() for task in tasks]


async def _execute_request(
    client: httpx.AsyncClient,
    request: CompletionRequest,
    defaults: Defaults,
    semaphore: Semaphore,
) -> ExecutionResult:
    endpoint = request.endpoint
    elapsed_s = 0.0
    for attempt in range(1, _MAX_ATTEMPTS + 1):
        completion: Completion | None = None
        error: ExecutionError | None = None
        retry_after: str | None = None
        async with semaphore:
            started_at = perf_counter()
            try:
                async with timeout(defaults.timeout_s):
                    completion = await request_completion(client, endpoint, request.input, defaults)
            except (TimeoutError, ProviderTimeoutError):
                error = ExecutionError("timeout", f"端点 {endpoint.name} 请求超时")
            except ProviderTransportError as exc:
                error = ExecutionError("transport", str(exc))
            except ProviderHTTPError as exc:
                error = ExecutionError("http", str(exc), exc.status_code)
                retry_after = exc.retry_after
            except ProviderResponseError as exc:
                error = ExecutionError("response", str(exc))
            except ConfigError as exc:
                error = ExecutionError("config", str(exc))
            elapsed_s += perf_counter() - started_at

        if error is None or attempt == _MAX_ATTEMPTS or not _is_retryable(error):
            break
        backoff_s = _INITIAL_BACKOFF_S * 2 ** (attempt - 1)
        delay_s = max(backoff_s, _retry_after_seconds(retry_after))
        if delay_s > _MAX_RETRY_DELAY_S:
            break
        await sleep(delay_s)

    return ExecutionResult(
        case_id=request.case_id,
        endpoint_name=endpoint.name,
        attempts=attempt,
        latency_ms=elapsed_s * 1000,
        completion=completion,
        error=error,
        sample=request.sample,
    )


def _is_retryable(error: ExecutionError) -> bool:
    status = error.http_status
    return error.kind in {"timeout", "transport"} or (
        status is not None and (status in {408, 429} or 500 <= status < 600)
    )


def _retry_after_seconds(header: str | None) -> float:
    if header is None:
        return 0.0
    value = header.strip()
    if value.isascii() and value.isdecimal():
        return float(value)
    try:
        deadline = parsedate_to_datetime(value)
    except (ValueError, OverflowError):
        return 0.0
    if deadline.tzinfo is None:
        deadline = deadline.replace(tzinfo=UTC)
    return max(0.0, (deadline - datetime.now(UTC)).total_seconds())
