"""Asynchronous adapter for OpenAI-compatible text completions."""

from dataclasses import dataclass
from os import environ
from typing import Annotated

import httpx
from pydantic import BaseModel, Field, NonNegativeInt, ValidationError

from promptbarrier.config import ConfigError
from promptbarrier.models import CaseInput, Defaults, Endpoint


@dataclass(frozen=True, slots=True)
class Completion:
    text: str
    input_tokens: int | None = None
    output_tokens: int | None = None


class ProviderError(RuntimeError):
    """The endpoint request could not produce a completion."""


class ProviderHTTPError(ProviderError):
    """The endpoint returned a non-success HTTP status."""

    def __init__(
        self, endpoint_name: str, status_code: int, retry_after: str | None = None
    ) -> None:
        self.status_code = status_code
        self.retry_after = retry_after
        super().__init__(f"端点 {endpoint_name} 返回 HTTP {status_code}")


class ProviderTimeoutError(ProviderError):
    """The HTTP request exceeded a client timeout."""


class ProviderTransportError(ProviderError):
    """The HTTP client failed to send or receive the request."""


class ProviderResponseError(ProviderError):
    """A successful HTTP response did not match the text completion contract."""


class _AssistantMessage(BaseModel):
    content: str


class _Choice(BaseModel):
    message: _AssistantMessage


class _Usage(BaseModel):
    prompt_tokens: NonNegativeInt | None = None
    completion_tokens: NonNegativeInt | None = None


class _ChatCompletion(BaseModel):
    choices: Annotated[list[_Choice], Field(min_length=1)]
    usage: _Usage | None = None


async def request_completion(
    client: httpx.AsyncClient, endpoint: Endpoint, case_input: CaseInput, defaults: Defaults
) -> Completion:
    """Send one text request and parse the first choice and available token counts."""
    request = httpx.Request(
        "POST",
        f"{str(endpoint.base_url).rstrip('/')}/chat/completions",
        headers=_request_headers(endpoint),
        json={
            "model": endpoint.model,
            "messages": [message.model_dump() for message in case_input.messages],
            "temperature": defaults.temperature,
            "max_tokens": defaults.max_tokens,
            "stream": False,
        },
        extensions={"timeout": httpx.Timeout(defaults.timeout_s).as_dict()},
    )

    try:
        # Endpoint-specific credentials should stay with the configured URL.
        response = await client.send(request, auth=None, follow_redirects=False)
    except httpx.TimeoutException:
        raise ProviderTimeoutError(f"端点 {endpoint.name} 请求超时") from None
    except httpx.RequestError:
        raise ProviderTransportError(f"端点 {endpoint.name} 的 HTTP 传输失败") from None

    if not response.is_success:
        raise ProviderHTTPError(
            endpoint.name, response.status_code, response.headers.get("Retry-After")
        )

    try:
        payload = _ChatCompletion.model_validate_json(response.content, strict=True)
    except ValidationError:
        raise ProviderResponseError(
            f"端点 {endpoint.name} 的 Chat Completions 响应格式无效"
        ) from None

    usage = payload.usage
    return Completion(
        text=payload.choices[0].message.content,
        input_tokens=usage.prompt_tokens if usage else None,
        output_tokens=usage.completion_tokens if usage else None,
    )


def _request_headers(endpoint: Endpoint) -> dict[str, str]:
    headers = {"Accept": "application/json"}
    env_name = endpoint.api_key_env
    if env_name is None:
        return headers

    key = environ.get(env_name, "").strip()
    if not key:
        raise ConfigError(f"端点 {endpoint.name} 所需的环境变量 {env_name} 未设置或为空")
    if not all("!" <= character <= "~" for character in key):
        raise ConfigError(f"端点 {endpoint.name} 的环境变量 {env_name} 不是有效的 Bearer 凭据")
    headers["Authorization"] = f"Bearer {key}"
    return headers
