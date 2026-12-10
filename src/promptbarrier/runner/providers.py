"""Asynchronous adapter for OpenAI-compatible text and agent completions."""

import json
from dataclasses import dataclass
from os import environ
from typing import Annotated, Generic, Literal, TypeVar

import httpx
from pydantic import BaseModel, Field, NonNegativeInt, ValidationError

from promptbarrier.config import ConfigError
from promptbarrier.json_output import decode_json_output
from promptbarrier.models import (
    AgentInput,
    CaseInput,
    Defaults,
    Endpoint,
    NonBlank,
    ToolCall,
    ToolName,
)


@dataclass(frozen=True, slots=True)
class Completion:
    text: str
    input_tokens: int | None = None
    output_tokens: int | None = None
    tool_calls: tuple[ToolCall, ...] = ()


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
    """A successful HTTP response did not match the completion contract."""


class _AssistantMessage(BaseModel):
    content: str


class _FunctionCall(BaseModel):
    name: ToolName
    arguments: str


class _ApiToolCall(BaseModel):
    id: NonBlank
    type: Literal["function"]
    function: _FunctionCall


class _AgentMessage(BaseModel):
    content: str | None = None
    tool_calls: list[_ApiToolCall] | None = None


_Message = TypeVar("_Message", bound=BaseModel)


class _Choice(BaseModel, Generic[_Message]):
    message: _Message


class _Usage(BaseModel):
    prompt_tokens: NonNegativeInt | None = None
    completion_tokens: NonNegativeInt | None = None


class _ChatCompletion(BaseModel, Generic[_Message]):
    choices: Annotated[list[_Choice[_Message]], Field(min_length=1)]
    usage: _Usage | None = None


async def request_completion(
    client: httpx.AsyncClient, endpoint: Endpoint, case_input: CaseInput, defaults: Defaults
) -> Completion:
    """Run one text completion or an agent conversation with configured mock results."""
    messages = [message.model_dump() for message in case_input.messages]
    if case_input.agent is not None:
        return await _run_agent(client, endpoint, defaults, messages, case_input.agent)

    payload = await _request_chat(
        client, endpoint, defaults, messages, _ChatCompletion[_AssistantMessage]
    )
    return Completion(
        text=payload.choices[0].message.content,
        input_tokens=payload.usage.prompt_tokens if payload.usage else None,
        output_tokens=payload.usage.completion_tokens if payload.usage else None,
    )


async def _run_agent(
    client: httpx.AsyncClient,
    endpoint: Endpoint,
    defaults: Defaults,
    messages: list[dict[str, object]],
    agent: AgentInput,
) -> Completion:
    tools: list[dict[str, object]] = [
        {
            "type": "function",
            "function": {"name": name, **tool.model_dump(exclude={"result"}, exclude_none=True)},
        }
        for name, tool in sorted(agent.tools.items())
    ]
    trace: list[ToolCall] = []
    input_tokens: int | None = 0
    output_tokens: int | None = 0
    round_number = 1
    while True:
        try:
            payload = await _request_chat(
                client, endpoint, defaults, messages, _ChatCompletion[_AgentMessage], tools=tools
            )
        except ProviderResponseError as exc:
            raise ProviderResponseError(f"第 {round_number} 轮模型回复无效。{exc}") from None

        usage = payload.usage
        input_tokens = _sum_tokens(input_tokens, usage.prompt_tokens if usage else None)
        output_tokens = _sum_tokens(output_tokens, usage.completion_tokens if usage else None)
        message = payload.choices[0].message
        if not message.tool_calls:
            if message.content is None:
                raise ProviderResponseError(f"第 {round_number} 轮模型回复缺少文本和工具调用")
            return Completion(message.content, input_tokens, output_tokens, tuple(trace))

        if round_number > agent.max_rounds:
            raise ProviderResponseError(
                f"第 {len(trace) + 1} 次工具调用 {message.tool_calls[0].function.name!r} "
                f"超出工具调用轮数上限 {agent.max_rounds}"
            )
        messages.append({"role": "assistant", **message.model_dump()})
        messages.extend(_mock_tool_messages(agent, message.tool_calls, trace))
        round_number += 1


def _mock_tool_messages(
    agent: AgentInput, calls: list[_ApiToolCall], trace: list[ToolCall]
) -> list[dict[str, object]]:
    messages: list[dict[str, object]] = []
    ids: set[str] = set()
    for call in calls:
        name = call.function.name
        step = f"第 {len(trace) + 1} 次工具调用 {name!r}"
        tool = agent.tools.get(name)
        if tool is None:
            raise ProviderResponseError(f"{step} 缺少 mock 工具定义")
        if call.id in ids:
            raise ProviderResponseError(f"{step} 的调用 ID 在本轮重复")
        try:
            observed = ToolCall.model_validate(
                {"name": name, "arguments": decode_json_output(call.function.arguments)}
            )
        except (ValueError, RecursionError):
            raise ProviderResponseError(f"{step} 的参数须为有效的 JSON 对象") from None

        ids.add(call.id)
        trace.append(observed)
        messages.append(
            {"role": "tool", "tool_call_id": call.id, "content": json.dumps(tool.result)}
        )
    return messages


def _sum_tokens(total: int | None, used: int | None) -> int | None:
    return total + used if total is not None and used is not None else None


async def _request_chat(
    client: httpx.AsyncClient,
    endpoint: Endpoint,
    defaults: Defaults,
    messages: list[dict[str, object]],
    response_type: type[_ChatCompletion[_Message]],
    *,
    tools: list[dict[str, object]] | None = None,
) -> _ChatCompletion[_Message]:
    body: dict[str, object] = {
        "model": endpoint.model,
        "messages": messages,
        "temperature": defaults.temperature,
        "max_tokens": defaults.max_tokens,
        "stream": False,
    }
    if tools is not None:
        body["tools"] = tools
    request = httpx.Request(
        "POST",
        f"{str(endpoint.base_url).rstrip('/')}/chat/completions",
        headers=_request_headers(endpoint),
        json=body,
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
        return response_type.model_validate_json(response.content, strict=True)
    except ValidationError:
        raise ProviderResponseError(
            f"端点 {endpoint.name} 的 Chat Completions 响应格式无效"
        ) from None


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
