"""Build, fingerprint, and atomically store baselines."""

import json
import os
from collections.abc import Iterable, Mapping, Sequence
from contextlib import suppress
from datetime import UTC, datetime
from fractions import Fraction
from hashlib import sha256
from math import ceil
from pathlib import Path
from tempfile import NamedTemporaryFile

from pydantic import ValidationError

from promptbarrier.config import ConfigError, format_validation_issue
from promptbarrier.json_output import decode_json_output
from promptbarrier.models import (
    Baseline,
    BaselineCase,
    BaselineEndpoint,
    BaselineTokens,
    Case,
    Endpoint,
    GateConfig,
    ToolCall,
)
from promptbarrier.runner.evaluation import CaseResult

_DEFAULT_BASELINE = "gate.baseline.json"


class BaselineError(ConfigError):
    """A baseline could not be built, read, or written."""


def baseline_path(config_path: Path, config: GateConfig) -> Path:
    """Locate the baseline relative to its YAML file unless an absolute path is configured."""
    return config_path.parent / (config.baseline or _DEFAULT_BASELINE)


def cases_digest(cases: Iterable[Case]) -> str:
    """Hash the validated cases with stable key, case, and tag ordering."""
    definitions = []
    for case in sorted(cases, key=lambda case: case.id):
        # Existing version 1 baselines hash the input without an agent field.
        excluded = {"input": {"agent"}} if case.input.agent is None else None
        definition = case.model_dump(mode="json", by_alias=True, exclude=excluded)
        for message, rendered in zip(
            case.input.messages,
            definition["input"]["messages"],
            strict=True,
        ):
            # content_file is excluded from API payloads, but its reference must
            # affect the case fingerprint along with the resolved file content.
            if message.content_file is not None:
                rendered["content_file"] = message.content_file
        definition["tags"] = sorted(set(case.tags))
        definitions.append(definition)
    try:
        payload = json.dumps(definitions, sort_keys=True, separators=(",", ":"), allow_nan=False)
    except ValueError:
        raise BaselineError("用例包含无法计算指纹的 JSON 数值") from None
    return _sha256(payload.encode("utf-8"))


def output_digest(text: str, *, tool_calls: Sequence[ToolCall] | None = None) -> str:
    """Hash the original reply and, for agent cases, the ordered tool calls."""
    if tool_calls is not None:
        text = json.dumps(
            {"text": text, "tool_calls": [call.model_dump(mode="json") for call in tool_calls]},
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        )
    return _sha256(text.encode("utf-8"))


def build_baseline(
    config: GateConfig,
    results: Iterable[CaseResult],
    *,
    created_at: datetime | None = None,
    reason: str | None = None,
) -> Baseline:
    """Build a snapshot from one evaluated result per configured endpoint and case."""
    evaluated: dict[tuple[str, str], CaseResult] = {}
    for result in results:
        key = (result.execution.endpoint_name, result.execution.case_id)
        if key in evaluated:
            raise BaselineError(f"端点 {key[0]!r} 的用例 {key[1]!r} 结果重复")
        evaluated[key] = result

    expected = {(endpoint.name, case.id) for endpoint in config.endpoints for case in config.cases}
    missing = expected - evaluated.keys()
    if missing:
        endpoint_name, case_id = min(missing)
        raise BaselineError(f"缺少端点 {endpoint_name!r} 的用例 {case_id!r} 结果")
    unexpected = evaluated.keys() - expected
    if unexpected:
        endpoint_name, case_id = min(unexpected)
        raise BaselineError(f"端点 {endpoint_name!r} 的用例 {case_id!r} 超出配置范围")

    cases = sorted(config.cases, key=lambda case: case.id)
    return Baseline(
        version=1,
        created_at=created_at if created_at is not None else datetime.now(UTC),
        cases_digest=cases_digest(cases),
        endpoints={
            endpoint.name: _build_endpoint(endpoint, cases, evaluated)
            for endpoint in sorted(config.endpoints, key=lambda endpoint: endpoint.name)
        },
        reason=reason,
    )


def load_baseline(path: str | Path = _DEFAULT_BASELINE) -> Baseline | None:
    """Return the validated UTF-8 baseline, or None when the file is absent."""
    source = Path(path)
    try:
        text = source.read_text(encoding="utf-8-sig")
    except FileNotFoundError:
        return None
    except UnicodeError:
        raise BaselineError(f"基线文件 {source} 须使用 UTF-8 编码") from None
    except ValueError:
        raise BaselineError(f"基线文件路径 {str(source)!r} 无效") from None
    except OSError as exc:
        raise BaselineError(
            f"无法读取基线文件 {source}（{exc.strerror or type(exc).__name__}）"
        ) from None

    try:
        document = decode_json_output(text)
    except (ValueError, RecursionError):
        raise BaselineError(f"基线文件 {source} 的 JSON 格式无效") from None
    return _validate_baseline(document, source)


def write_baseline(path: str | Path, baseline: Baseline) -> None:
    """Validate and replace a baseline using a flushed temporary file beside it."""
    target = Path(path)
    validated = _validate_baseline(baseline.model_dump(warnings=False), target)
    excluded = {"reason"} if validated.reason is None else None
    payload = validated.model_dump_json(indent=2, exclude=excluded) + "\n"
    temporary_path: Path | None = None
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            newline="\n",
            dir=target.parent,
            prefix=f".{target.name}.",
            suffix=".tmp",
            delete=False,
        ) as stream:
            temporary_path = Path(stream.name)
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary_path, target)
        temporary_path = None
    except OSError as exc:
        raise BaselineError(
            f"无法写入基线文件 {target}（{exc.strerror or type(exc).__name__}）"
        ) from None
    finally:
        if temporary_path is not None:
            with suppress(OSError):
                temporary_path.unlink(missing_ok=True)


def _build_endpoint(
    endpoint: Endpoint, cases: Sequence[Case], evaluated: Mapping[tuple[str, str], CaseResult]
) -> BaselineEndpoint:
    records: dict[str, BaselineCase] = {}
    costs: list[Fraction] = []
    passed_weight = 0
    for case in cases:
        result = evaluated[endpoint.name, case.id]
        status = result.status
        completion = result.execution.completion
        if status == "error" or result.assertion is None or completion is None:
            raise BaselineError(f"端点 {endpoint.name!r} 的用例 {case.id!r} 缺少有效评测结果")
        if status == "pass":
            passed_weight += case.weight

        tokens = BaselineTokens(input=completion.input_tokens, output=completion.output_tokens)
        cost = _request_cost(tokens, endpoint)
        if cost is not None:
            costs.append(cost)
        records[case.id] = BaselineCase(
            status=status,
            latency_ms=result.execution.latency_ms,
            tokens=tokens,
            cost_usd=_rounded_cost(cost),
            output_digest=output_digest(
                completion.text,
                tool_calls=completion.tool_calls if case.input.agent is not None else None,
            ),
        )

    latencies = sorted(record.latency_ms for record in records.values())
    total_cost = sum(costs, Fraction()) if len(costs) == len(records) else None
    return BaselineEndpoint(
        pass_rate=passed_weight / sum(case.weight for case in cases),
        p95_latency_ms=latencies[ceil(0.95 * len(latencies)) - 1],
        total_cost_usd=_rounded_cost(total_cost),
        cases=records,
    )


def _request_cost(tokens: BaselineTokens, endpoint: Endpoint) -> Fraction | None:
    input_price = endpoint.price_per_1k_input
    output_price = endpoint.price_per_1k_output
    if tokens.input is None or tokens.output is None or input_price is None or output_price is None:
        return None
    return (
        tokens.input * Fraction(str(input_price)) + tokens.output * Fraction(str(output_price))
    ) / 1000


def _rounded_cost(cost: Fraction | None) -> float | None:
    if cost is None:
        return None
    microdollars = int(cost * 1_000_000 + Fraction(1, 2))
    try:
        return microdollars / 1_000_000
    except OverflowError:
        raise BaselineError("费用超出基线支持的数值范围") from None


def _validate_baseline(document: object, path: Path) -> Baseline:
    try:
        return Baseline.model_validate(document)
    except ValidationError as exc:
        details = "\n".join(
            format_validation_issue(issue)
            for issue in exc.errors(include_url=False, include_context=False, include_input=False)
        )
        raise BaselineError(f"基线文件 {path} 校验失败\n{details}") from None


def _sha256(payload: bytes) -> str:
    return f"sha256:{sha256(payload).hexdigest()}"
