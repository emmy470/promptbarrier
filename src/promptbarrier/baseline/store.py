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
    BaselineSample,
    BaselineTokens,
    Case,
    Defaults,
    Endpoint,
    GateConfig,
    Thresholds,
    ToolCall,
    combine_output_digests,
)
from promptbarrier.runner.evaluation import CaseResult
from promptbarrier.sampling import case_accepted, effective_samples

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
        if case.input.agent is None:
            if case.samples is None:
                definition = case.model_dump(
                    mode="json", by_alias=True, exclude={"input": {"agent"}, "samples": True}
                )
            else:
                definition = case.model_dump(
                    mode="json", by_alias=True, exclude={"input": {"agent"}}
                )
        elif case.samples is None:
            definition = case.model_dump(mode="json", by_alias=True, exclude={"samples"})
        else:
            definition = case.model_dump(mode="json", by_alias=True)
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
            endpoint.name: _build_endpoint(
                endpoint, cases, evaluated, config.thresholds, config.defaults
            )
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
    endpoint: Endpoint,
    cases: Sequence[Case],
    evaluated: Mapping[tuple[str, str], CaseResult],
    thresholds: Thresholds,
    defaults: Defaults,
) -> BaselineEndpoint:
    records: dict[str, BaselineCase] = {}
    costs: list[Fraction | None] = []
    latencies: list[float] = []
    passed_weight = 0
    for case in cases:
        result = evaluated[endpoint.name, case.id]
        expected_samples = effective_samples(defaults, case)
        if len(result.samples) != expected_samples:
            raise BaselineError(
                f"端点 {endpoint.name!r} 的用例 {case.id!r} 样本数 "
                f"{len(result.samples)} 与配置 {expected_samples} 不一致"
            )
        status = result.status
        if status == "error" or any(
            sample.error is not None
            or sample.assertion is None
            or sample.execution.completion is None
            for sample in result.samples
        ):
            raise BaselineError(f"端点 {endpoint.name!r} 的用例 {case.id!r} 缺少有效评测结果")
        assert status in {"pass", "fail", "flaky"}
        samples = result.samples
        passed_samples = sum(sample.status == "pass" for sample in samples)
        if case_accepted(status, passed_samples, len(samples), case, thresholds):
            passed_weight += case.weight

        input_tokens = _sum_known(
            sample.execution.completion.input_tokens
            for sample in samples
            if sample.execution.completion is not None
        )
        output_tokens = _sum_known(
            sample.execution.completion.output_tokens
            for sample in samples
            if sample.execution.completion is not None
        )
        tokens = BaselineTokens(input=input_tokens, output=output_tokens)
        cost = _request_cost(tokens, endpoint)
        costs.append(cost)
        sample_latencies = [sample.execution.latency_ms for sample in samples]
        latencies.extend(sample_latencies)
        sample_digests = [
            output_digest(
                sample.execution.completion.text,
                tool_calls=(
                    sample.execution.completion.tool_calls if case.input.agent is not None else None
                ),
            )
            for sample in samples
            if sample.execution.completion is not None
        ]
        if len(samples) > 1:
            sample_records = [
                BaselineSample(
                    status="pass" if sample.status == "pass" else "fail",
                    latency_ms=sample.execution.latency_ms,
                    output_digest=digest,
                )
                for sample, digest in zip(samples, sample_digests, strict=True)
            ]
            output_fingerprint = combine_output_digests(sample_digests)
            records[case.id] = BaselineCase(
                status=status,
                latency_ms=sum(sample_latencies) / len(sample_latencies),
                tokens=tokens,
                cost_usd=_rounded_cost(cost),
                output_digest=output_fingerprint,
                sample_count=len(samples),
                passed_samples=passed_samples,
                samples=sample_records,
            )
        else:
            output_fingerprint = sample_digests[0]
            records[case.id] = BaselineCase(
                status=status,
                latency_ms=sum(sample_latencies) / len(sample_latencies),
                tokens=tokens,
                cost_usd=_rounded_cost(cost),
                output_digest=output_fingerprint,
            )

    sorted_latencies = sorted(latencies)
    total_cost = (
        sum((cost for cost in costs if cost is not None), Fraction())
        if all(cost is not None for cost in costs)
        else None
    )
    return BaselineEndpoint(
        pass_rate=passed_weight / sum(case.weight for case in cases),
        p95_latency_ms=sorted_latencies[ceil(0.95 * len(sorted_latencies)) - 1],
        total_cost_usd=_rounded_cost(total_cost),
        cases=records,
    )


def _sum_known(values: Iterable[int | None]) -> int | None:
    total: int | None = 0
    for value in values:
        if value is None:
            return None
        assert total is not None
        total += value
    return total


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
