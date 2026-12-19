"""Typed declarations for the version 1 gate configuration and baseline."""

import json
import re
from collections.abc import Iterable, Iterator
from datetime import datetime
from hashlib import sha256
from pathlib import Path
from typing import Annotated, Literal, Self, cast

from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError
from jsonschema.protocols import Validator
from jsonschema.validators import validator_for
from pydantic import (
    AnyHttpUrl,
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    JsonValue,
    NonNegativeFloat,
    NonNegativeInt,
    PositiveFloat,
    PositiveInt,
    SerializerFunctionWrapHandler,
    StringConstraints,
    ValidationError,
    ValidationInfo,
    field_validator,
    model_serializer,
    model_validator,
)
from pydantic_core import InitErrorDetails

from promptbarrier.prompt_files import PromptFileError, read_prompt_content

NonBlank = Annotated[str, StringConstraints(pattern=r"\S")]
UnitFraction = Annotated[float, Field(ge=0, le=1)]
JsonSchema = dict[str, JsonValue] | bool
TextAssertionType = Literal["exact", "contains", "not_contains", "regex", "not_regex"]
ToolName = Annotated[str, StringConstraints(pattern=r"^[a-zA-Z0-9_-]{1,64}$")]
Sha256Digest = Annotated[str, StringConstraints(pattern=r"^sha256:[0-9a-f]{64}$")]
ASSERTION_TYPES = frozenset(
    {
        "exact",
        "contains",
        "not_contains",
        "regex",
        "not_regex",
        "json_schema",
        "llm_judge",
        "tool_sequence",
    }
)


class _ConfigModel(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", allow_inf_nan=False)


class Defaults(_ConfigModel):
    timeout_s: PositiveFloat = 30.0
    temperature: Annotated[float, Field(ge=0, le=2)] = 0.0
    max_tokens: PositiveInt = 1024
    concurrency: PositiveInt = 8
    samples: PositiveInt = 1


class Endpoint(_ConfigModel):
    name: NonBlank
    provider: Literal["openai-compatible"]
    base_url: AnyHttpUrl
    model: NonBlank
    api_key_env: Annotated[str, StringConstraints(pattern=r"^[a-zA-Z_][a-zA-Z0-9_]*$")] | None = (
        None
    )
    price_per_1k_input: NonNegativeFloat | None = None
    price_per_1k_output: NonNegativeFloat | None = None

    @field_validator("base_url")
    @classmethod
    def check_base_url(cls, value: AnyHttpUrl) -> AnyHttpUrl:
        if any(
            part is not None
            for part in (value.username, value.password, value.query, value.fragment)
        ):
            raise ValueError("端点地址须为不含凭据、查询参数和片段的 API 基础地址")
        return value

    @field_validator("api_key_env", mode="before")
    @classmethod
    def normalize_empty_env(cls, value: object) -> object:
        return None if value == "" else value


class Message(_ConfigModel):
    role: Literal["system", "user", "assistant"]
    content: str | None = None
    content_file: NonBlank | None = Field(default=None, exclude=True)

    @model_validator(mode="after")
    def resolve_content(self, info: ValidationInfo) -> Self:
        if (self.content is None) == (self.content_file is None):
            raise ValidationError.from_exception_data(
                type(self).__name__,
                [_issue_at(("content",), "content 与 content_file 须且只能填写一个")],
            )
        if self.content_file is None:
            return self

        context = info.context or {}
        base_dir = context.get("content_base_dir")
        if not isinstance(base_dir, Path):
            raise ValidationError.from_exception_data(
                type(self).__name__,
                [_issue_at(("content_file",), "content_file 只能通过 load_config 加载")],
            )
        try:
            self.content = read_prompt_content(base_dir, self.content_file)
        except PromptFileError as exc:
            raise ValidationError.from_exception_data(
                type(self).__name__,
                [_issue_at(("content_file",), str(exc))],
            ) from None
        return self


class MockTool(_ConfigModel):
    description: NonBlank | None = None
    parameters: dict[str, JsonValue] = {"type": "object"}
    result: JsonValue

    @field_validator("parameters")
    @classmethod
    def check_parameters(cls, value: dict[str, JsonValue]) -> dict[str, JsonValue]:
        if value.get("type") != "object":
            raise ValueError("工具参数的 JSON Schema 须声明 type: object")
        _check_json_schema(cls.__name__, value)
        return value


class AgentInput(_ConfigModel):
    tools: Annotated[dict[ToolName, MockTool], Field(min_length=1)]
    max_rounds: PositiveInt = 4


class CaseInput(_ConfigModel):
    messages: Annotated[list[Message], Field(min_length=1)]
    agent: AgentInput | None = None


class TextAssertion(_ConfigModel):
    type: TextAssertionType
    value: str

    @field_validator("value")
    @classmethod
    def check_regex(cls, value: str, info: ValidationInfo) -> str:
        if info.data.get("type") in {"regex", "not_regex"}:
            try:
                re.compile(value)
            except (re.error, OverflowError, RecursionError) as exc:
                raise ValueError("无效的 Python 正则表达式") from exc
        return value


class JsonSchemaAssertion(_ConfigModel):
    type: Literal["json_schema"]
    json_schema: JsonSchema

    @field_validator("json_schema", mode="before")
    @classmethod
    def require_schema_type(cls, value: object) -> object:
        if not isinstance(value, (dict, bool)):
            raise ValueError("JSON Schema 须为对象或布尔值")
        return value

    @field_validator("json_schema")
    @classmethod
    def check_json_schema(cls, value: JsonSchema) -> JsonSchema:
        if isinstance(value, dict):
            _check_json_schema(cls.__name__, value)
        return value


class ToolCall(_ConfigModel):
    name: ToolName
    arguments: dict[str, JsonValue]


class ToolSequenceAssertion(_ConfigModel):
    type: Literal["tool_sequence"]
    value: list[ToolCall]


class JudgeAssertion(_ConfigModel):
    type: Literal["llm_judge"]
    endpoint: NonBlank
    rubric: NonBlank
    min_score: UnitFraction


Assertion = Annotated[
    TextAssertion | JsonSchemaAssertion | JudgeAssertion | ToolSequenceAssertion,
    Field(discriminator="type"),
]


class Case(_ConfigModel):
    id: NonBlank
    description: str | None = None
    tags: list[NonBlank] = Field(default_factory=list)
    weight: PositiveInt = 1
    samples: PositiveInt | None = None
    input: CaseInput
    assertion: Assertion | Annotated[list[Assertion], Field(min_length=1)] = Field(alias="assert")
    expect: Literal["pass", "fail"] = "pass"

    @model_validator(mode="after")
    def check_assertions(self) -> Self:
        issues: list[InitErrorDetails] = []
        if isinstance(self.assertion, list) and self.expect == "fail":
            issues.append(
                _issue_at(("expect",), "断言列表只支持 expect: pass，expect: fail 仅用于单个断言")
            )

        judge_positions: list[int] = []
        for position, assertion in enumerate(assertions_of(self)):
            if isinstance(assertion, JudgeAssertion):
                judge_positions.append(position)
            if isinstance(assertion, ToolSequenceAssertion):
                agent = self.input.agent
                if agent is None:
                    issues.append(_issue_at(("input", "agent"), "工具调用序列断言须配置 mock 工具"))
                    continue
                issues.extend(
                    _assert_issue(
                        self,
                        position,
                        ("value", index, "name"),
                        "未声明此工具",
                    )
                    for index, call in enumerate(assertion.value)
                    if call.name not in agent.tools
                )
        if len(judge_positions) > 1:
            issues.append(
                _assert_issue(
                    self,
                    judge_positions[1],
                    (),
                    "同一样本最多配置一个 llm_judge 断言",
                )
            )
        if issues:
            raise ValidationError.from_exception_data(type(self).__name__, issues)
        return self


def assertions_of(case: Case) -> tuple[Assertion, ...]:
    """Return the case assertions in configuration order."""
    if isinstance(case.assertion, list):
        return tuple(case.assertion)
    return (case.assertion,)


def _assert_issue(
    case: Case,
    position: int,
    tail: tuple[str | int, ...],
    message: str,
) -> InitErrorDetails:
    location: tuple[str | int, ...] = ("assert",)
    if isinstance(case.assertion, list):
        location += (position,)
    return _issue_at((*location, *tail), message)


class Thresholds(_ConfigModel):
    min_pass_rate: UnitFraction | None = None
    min_sample_pass_rate: UnitFraction = 1.0
    max_case_cost_usd: NonNegativeFloat | None = None
    max_total_cost_increase_pct: NonNegativeFloat | None = None
    max_p95_latency_ms: PositiveFloat | None = None
    fail_on_critical_tag: bool = False


class GateConfig(_ConfigModel):
    version: Annotated[int, Field(ge=1, le=1)]
    defaults: Defaults = Field(default_factory=Defaults)
    endpoints: Annotated[list[Endpoint], Field(min_length=1)]
    cases: Annotated[list[Case], Field(min_length=1)]
    thresholds: Thresholds = Field(default_factory=Thresholds)
    baseline: NonBlank | None = None

    @model_validator(mode="after")
    def check_references(self) -> Self:
        issues = [
            _issue_at(("endpoints", index, "name"), "端点名称重复")
            for index in _duplicate_indexes(endpoint.name for endpoint in self.endpoints)
        ]
        issues.extend(
            _issue_at(("cases", index, "id"), "用例 ID 重复")
            for index in _duplicate_indexes(case.id for case in self.cases)
        )

        endpoint_names = {endpoint.name for endpoint in self.endpoints}
        for index, case in enumerate(self.cases):
            for position, assertion in enumerate(assertions_of(case)):
                if (
                    isinstance(assertion, JudgeAssertion)
                    and assertion.endpoint not in endpoint_names
                ):
                    tail: tuple[str | int, ...] = ("endpoint",)
                    location: tuple[str | int, ...] = (
                        ("cases", index, "assert", position, *tail)
                        if isinstance(case.assertion, list)
                        else ("cases", index, "assert", *tail)
                    )
                    issues.append(_issue_at(location, "评审端点未在 endpoints 中声明"))
        if issues:
            raise ValidationError.from_exception_data(type(self).__name__, issues)
        return self


class BaselineTokens(_ConfigModel):
    input: NonNegativeInt | None
    output: NonNegativeInt | None


class BaselineSample(_ConfigModel):
    status: Literal["pass", "fail"]
    latency_ms: NonNegativeFloat
    output_digest: Sha256Digest


class BaselineCase(_ConfigModel):
    status: Literal["pass", "fail", "flaky"]
    latency_ms: NonNegativeFloat
    tokens: BaselineTokens
    cost_usd: NonNegativeFloat | None
    output_digest: Sha256Digest
    sample_count: PositiveInt | None = None
    passed_samples: NonNegativeInt | None = None
    samples: Annotated[list[BaselineSample], Field(min_length=2)] | None = None

    @model_validator(mode="after")
    def check_sample_metadata(self) -> Self:
        metadata = (self.sample_count, self.passed_samples, self.samples)
        if all(value is None for value in metadata):
            if self.status == "flaky":
                raise ValueError("flaky 基线用例须包含样本明细")
            return self
        if any(value is None for value in metadata):
            raise ValueError("sample_count、passed_samples 与 samples 须同时填写")
        assert self.sample_count is not None
        assert self.passed_samples is not None
        assert self.samples is not None
        if self.sample_count != len(self.samples):
            raise ValueError("sample_count 与 samples 数量不一致")
        passed = sum(sample.status == "pass" for sample in self.samples)
        if self.passed_samples != passed:
            raise ValueError("passed_samples 与样本状态不一致")
        if passed == len(self.samples):
            expected_status = "pass"
        elif passed == 0:
            expected_status = "fail"
        else:
            expected_status = "flaky"
        if self.status != expected_status:
            raise ValueError("status 与样本状态不一致")
        expected_digest = combine_output_digests([sample.output_digest for sample in self.samples])
        if self.output_digest != expected_digest:
            raise ValueError("output_digest 与样本指纹不一致")
        return self

    @model_serializer(mode="wrap")
    def serialize_case(self, handler: SerializerFunctionWrapHandler) -> dict[str, object]:
        data = cast(dict[str, object], handler(self))
        if self.sample_count is None:
            for key in ("sample_count", "passed_samples", "samples"):
                data.pop(key, None)
        return data


class BaselineEndpoint(_ConfigModel):
    pass_rate: UnitFraction
    p95_latency_ms: NonNegativeFloat
    total_cost_usd: NonNegativeFloat | None
    cases: Annotated[dict[NonBlank, BaselineCase], Field(min_length=1)]


class Baseline(_ConfigModel):
    version: Annotated[int, Field(ge=1, le=1)]
    created_at: AwareDatetime
    cases_digest: Sha256Digest
    endpoints: Annotated[dict[NonBlank, BaselineEndpoint], Field(min_length=1)]
    reason: NonBlank | None = None

    @field_validator("created_at", mode="before")
    @classmethod
    def parse_created_at(cls, value: object) -> object:
        return datetime.fromisoformat(value) if isinstance(value, str) else value


def combine_output_digests(digests: Iterable[str]) -> str:
    """Hash ordered sample output digests into one deterministic fingerprint."""
    payload = json.dumps(list(digests), ensure_ascii=True, separators=(",", ":"))
    return f"sha256:{sha256(payload.encode('utf-8')).hexdigest()}"


def _check_json_schema(title: str, value: dict[str, JsonValue]) -> None:
    validator: type[Validator] = Draft202012Validator
    if "$schema" in value:
        dialect = value["$schema"]
        if isinstance(dialect, str):
            validator = validator_for(value, default=Draft202012Validator)
        if not isinstance(dialect, str) or (
            validator is Draft202012Validator
            and dialect.rstrip("#") != Draft202012Validator.META_SCHEMA["$id"]
        ):
            issue = _issue_at(("$schema",), "请声明受支持的 JSON Schema 草案 URI")
            raise ValidationError.from_exception_data(title, [issue])

    try:
        validator.check_schema(value)
    except SchemaError as exc:
        issue = _issue_at(tuple(exc.path), "无效的 JSON Schema 定义")
        raise ValidationError.from_exception_data(title, [issue]) from exc


def _issue_at(location: tuple[str | int, ...], message: str) -> InitErrorDetails:
    return InitErrorDetails(
        type="value_error", loc=location, input=None, ctx={"error": ValueError(message)}
    )


def _duplicate_indexes(values: Iterable[str]) -> Iterator[int]:
    seen: set[str] = set()
    for index, value in enumerate(values):
        if value in seen:
            yield index
        seen.add(value)
