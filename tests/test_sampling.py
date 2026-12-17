import asyncio
import json
from collections.abc import Callable
from copy import deepcopy
from datetime import UTC, datetime
from html import unescape
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock
from xml.etree.ElementTree import fromstring

import httpx
import pytest
import yaml
from pydantic import ValidationError
from typer.testing import CliRunner, Result

from promptbarrier import cli
from promptbarrier.assertions import AssertionResult
from promptbarrier.baseline.diff import evaluate_gate
from promptbarrier.baseline.store import (
    BaselineError,
    build_baseline,
    cases_digest,
    load_baseline,
    output_digest,
    write_baseline,
)
from promptbarrier.config import load_config
from promptbarrier.integrations import github_action
from promptbarrier.models import Baseline, Case, GateConfig, Thresholds, combine_output_digests
from promptbarrier.report import OutputFormat, render_results
from promptbarrier.runner import executor
from promptbarrier.runner.evaluation import (
    CaseResult,
    SampleResult,
    evaluate,
    evaluation_error_code,
)
from promptbarrier.runner.executor import ExecutionResult
from promptbarrier.runner.providers import Completion
from promptbarrier.sampling import case_accepted, rounded_sample_rate, sample_rate_meets

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"


def endpoint(name: str, **extra: object) -> dict[str, object]:
    return {
        "name": name,
        "provider": "openai-compatible",
        "base_url": f"https://{name}.example.test/v1",
        "model": f"synthetic-{name}",
        **extra,
    }


def case(
    case_id: str,
    *,
    tags: list[str] | None = None,
    samples: int | None = None,
    assertion: dict[str, object] | None = None,
) -> dict[str, object]:
    item: dict[str, object] = {
        "id": case_id,
        "tags": tags or [],
        "input": {"messages": [{"role": "user", "content": case_id}]},
        "assert": assertion or {"type": "exact", "value": "OK"},
    }
    if samples is not None:
        item["samples"] = samples
    return item


def completion(
    text: str, input_tokens: int | None = 5, output_tokens: int | None = 0
) -> httpx.Response:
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
    path = tmp_path / "gate.yaml"
    path.write_text(yaml.safe_dump(document, allow_unicode=True), encoding="utf-8")
    monkeypatch.setattr(
        cli,
        "AsyncClient",
        lambda: httpx.AsyncClient(transport=httpx.MockTransport(respond)),
    )
    return CliRunner().invoke(cli.app, ["run", "--config", str(path), *args])


def sampled_result(
    case_id: str,
    endpoint_name: str,
    outputs: list[str],
    latencies: list[float],
    tokens: list[tuple[int | None, int | None]],
    passed: list[bool],
) -> CaseResult:
    samples = tuple(
        SampleResult(
            sample=index,
            execution=ExecutionResult(
                case_id,
                endpoint_name,
                1,
                latencies[index],
                Completion(outputs[index], tokens[index][0], tokens[index][1]),
                None,
                index,
            ),
            expect="pass",
            assertion=AssertionResult(passed[index], None if passed[index] else "合成断言失败"),
        )
        for index in range(len(outputs))
    )
    first = samples[0]
    return CaseResult(
        first.execution,
        "pass",
        assertion=first.assertion,
        sample_results=samples,
    )


def test_case_samples_change_fingerprint_only_when_declared() -> None:
    config = load_config(EXAMPLES / "gate.yaml")
    first, second = config.cases
    original = cases_digest(config.cases)

    assert original == ("sha256:e5f2a161e8a6040098b9969f51c7d75f2f3bfcdd0a08ad0d178f2849a3f41e7d")
    assert cases_digest([first.model_copy(update={"samples": 3}), second]) != original
    assert cases_digest([first.model_copy(update={"samples": 1}), second]) != original


@pytest.mark.asyncio
async def test_execution_fans_out_samples_with_shared_concurrency() -> None:
    config = GateConfig.model_validate(
        {
            "version": 1,
            "defaults": {"concurrency": 2, "samples": 3},
            "endpoints": [endpoint("e0"), endpoint("e1")],
            "cases": [case("c0"), case("c1", samples=2), case("c2", samples=3)],
        }
    )
    in_flight = 0
    peak = 0

    async def respond(request: httpx.Request) -> httpx.Response:
        nonlocal in_flight, peak
        in_flight += 1
        peak = max(peak, in_flight)
        try:
            await asyncio.sleep(0.01)
            content = json.loads(request.content)["messages"][0]["content"]
            return completion(content)
        finally:
            in_flight -= 1

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        results = await executor.execute(client, config)

    expected = [
        (endpoint_name, case_id, sample)
        for endpoint_name in ("e0", "e1")
        for case_id, count in (("c0", 3), ("c1", 2), ("c2", 3))
        for sample in range(count)
    ]
    assert [(item.endpoint_name, item.case_id, item.sample) for item in results] == expected
    assert peak == config.defaults.concurrency == 2


@pytest.mark.asyncio
async def test_each_sample_retries_independently_with_its_own_attempt_count(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sleep = AsyncMock()
    monkeypatch.setattr(executor, "sleep", sleep)
    config = GateConfig.model_validate(
        {
            "version": 1,
            "defaults": {"concurrency": 1, "samples": 2},
            "endpoints": [endpoint("candidate")],
            "cases": [case("case-1")],
        }
    )
    responses = iter([httpx.Response(503), completion("OK"), completion("OK")])

    async def respond(request: httpx.Request) -> httpx.Response:
        return next(responses)

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        results = await executor.execute(client, config)

    assert [(item.sample, item.attempts, item.status) for item in results] == [
        (0, 2, "ok"),
        (1, 1, "ok"),
    ]
    assert sleep.await_count == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("outputs", "status", "passed", "exit_code"),
    [
        (["OK", "OK", "OK"], "pass", 3, 0),
        (["OK", "SYNTHETIC-FAIL", "OK"], "flaky", 2, 1),
        (["NO", "NO", "NO"], "fail", 0, 1),
    ],
)
async def test_evaluate_aggregates_samples_and_failure_diagnostics(
    outputs: list[str], status: str, passed: int, exit_code: int
) -> None:
    config = GateConfig.model_validate(
        {
            "version": 1,
            "defaults": {"concurrency": 1, "samples": 3},
            "endpoints": [endpoint("candidate")],
            "cases": [case("case-1")],
        }
    )
    replies = iter(outputs)

    async def respond(request: httpx.Request) -> httpx.Response:
        return completion(next(replies))

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        results = await evaluate(client, config)

    (result,) = results
    assert result.status == status
    assert result.passed_samples == passed
    assert result.total_samples == 3
    assert [sample.sample for sample in result.samples] == [0, 1, 2]
    if status == "pass":
        assert result.reason is None
    elif status == "flaky":
        assert result.assertion_status is None and result.is_flaky
        assert result.sample_pass_rate == pytest.approx(2 / 3)
        assert result.reason is not None and "失败样本：样本 2/3" in result.reason
    else:
        assert result.assertion_status == "fail"
        assert result.reason is not None and "全部样本失败：样本 1/3" in result.reason
    assert "SYNTHETIC-FAIL" not in (result.reason or "")
    assert evaluate_gate(config, results).exit_code == exit_code


@pytest.mark.asyncio
async def test_partial_sample_execution_error_returns_exit_code_three() -> None:
    config = GateConfig.model_validate(
        {
            "version": 1,
            "defaults": {"concurrency": 1, "samples": 3},
            "endpoints": [endpoint("candidate")],
            "cases": [case("case-1")],
        }
    )
    responses = iter([completion("OK"), httpx.Response(403), completion("OK")])

    async def respond(request: httpx.Request) -> httpx.Response:
        return next(responses)

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        results = await evaluate(client, config)

    (result,) = results
    assert result.status == "error"
    assert result.passed_samples == 2
    assert [sample.status for sample in result.samples] == ["pass", "error", "pass"]
    assert [error.kind for error in result.errors] == ["http"]
    assert result.reason is not None and "样本 2/3 执行失败" in result.reason
    assert evaluation_error_code(results) == 3
    gate = evaluate_gate(config, results)
    assert gate.exit_code == 3
    assert not gate.endpoints and not gate.issues


@pytest.mark.asyncio
async def test_configuration_error_in_one_sample_takes_priority_over_http_errors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    key = "PROMPTBARRIER_TEST_SAMPLING_MISSING_KEY"
    monkeypatch.delenv(key, raising=False)
    config = GateConfig.model_validate(
        {
            "version": 1,
            "defaults": {"concurrency": 2, "samples": 2},
            "endpoints": [
                endpoint("missing-key", api_key_env=key),
                endpoint("rejected"),
            ],
            "cases": [case("case-1")],
        }
    )

    def respond(request: httpx.Request) -> httpx.Response:
        assert request.url.host == "rejected.example.test"
        return httpx.Response(403)

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        results = await evaluate(client, config)

    assert {result.status for result in results} == {"error"}
    assert evaluation_error_code(results) == 2
    assert evaluate_gate(config, results).exit_code == 2


@pytest.mark.asyncio
async def test_judge_requests_pair_with_samples_and_skips_candidate_errors() -> None:
    config = GateConfig.model_validate(
        {
            "version": 1,
            "defaults": {"concurrency": 1, "samples": 2},
            "endpoints": [endpoint("candidate"), endpoint("review")],
            "cases": [
                case(
                    "judged",
                    assertion={
                        "type": "llm_judge",
                        "endpoint": "review",
                        "rubric": "确认样本回答",
                        "min_score": 0.8,
                    },
                )
            ],
        }
    )
    candidate_outputs: list[str] = []
    judge_inputs: list[str] = []

    def respond(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        if request.url.host == "review.example.test":
            material = json.loads(body["messages"][1]["content"])
            judge_inputs.append(material["candidate_output"])
            score = 0.5 if material["candidate_output"] == "candidate-0" else 1.0
            return completion(json.dumps({"score": score}))
        output = f"candidate-{len(candidate_outputs)}"
        candidate_outputs.append(output)
        return completion(output)

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        results = await evaluate(client, config, endpoint_names=["candidate"])

    (result,) = results
    assert judge_inputs == candidate_outputs == ["candidate-0", "candidate-1"]
    assert result.status == "flaky" and result.passed_samples == 1
    assert [sample.judge.sample for sample in result.samples if sample.judge] == [0, 1]
    assert [sample.assertion_status for sample in result.samples] == ["fail", "pass"]
    document = json.loads(render_results(results, OutputFormat.JSON))
    sampled_json = document["results"][0]
    assert sampled_json["judge"]["endpoint"] == "review"
    assert sampled_json["judge"]["attempts"] == 2
    assert sampled_json["judge"]["tokens"] == {"input": 10, "output": 0}
    assert [sample["judge"]["tokens"] for sample in sampled_json["samples"]] == [
        {"input": 5, "output": 0},
        {"input": 5, "output": 0},
    ]

    state = {"candidate": 0}

    def respond_with_error(request: httpx.Request) -> httpx.Response:
        if request.url.host == "review.example.test":
            return completion('{"score": 1}')
        state["candidate"] += 1
        if state["candidate"] == 1:
            return httpx.Response(403)
        return completion("candidate-1")

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond_with_error)) as client:
        results = await evaluate(client, config, endpoint_names=["candidate"])

    (result,) = results
    assert result.status == "error"
    assert result.samples[0].error is not None and result.samples[0].judge is None
    assert result.samples[1].judge is not None


@pytest.mark.parametrize(
    ("tags", "minimum", "fail_on_critical", "outputs", "exit_code", "rule"),
    [
        ([], 0.67, True, ["OK", "NO", "OK"], 0, None),
        ([], 0.68, True, ["OK", "NO", "OK"], 1, "min_sample_pass_rate"),
        ([], 1.0, True, ["OK", "NO", "OK"], 1, "min_sample_pass_rate"),
        (["critical"], 0.67, True, ["OK", "NO", "OK"], 1, "fail_on_critical_tag"),
        (["critical"], 0.67, True, ["OK", "OK", "OK"], 0, None),
    ],
)
def test_sample_threshold_gate_rules(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    tags: list[str],
    minimum: float,
    fail_on_critical: bool,
    outputs: list[str],
    exit_code: int,
    rule: str | None,
) -> None:
    document: dict[str, Any] = {
        "version": 1,
        "defaults": {"concurrency": 1, "samples": 3},
        "endpoints": [endpoint("candidate")],
        "cases": [case("case-1", tags=tags)],
        "thresholds": {
            "min_pass_rate": 0,
            "min_sample_pass_rate": minimum,
            "fail_on_critical_tag": fail_on_critical,
        },
    }
    replies = iter(outputs)

    def respond(request: httpx.Request) -> httpx.Response:
        return completion(next(replies))

    result = invoke_run(tmp_path, monkeypatch, document, respond, "--format", "json")

    assert result.exit_code == exit_code
    report = json.loads(result.stdout)
    output = report["results"][0]
    expected_status = "pass" if outputs == ["OK", "OK", "OK"] else "flaky"
    assert output["status"] == expected_status
    assert (output["sample_count"], output["passed_samples"]) == (
        3,
        3 if outputs == ["OK", "OK", "OK"] else 2,
    )
    issues = report["gate"]["issues"]
    if rule is None:
        assert not issues and report["gate"]["exit_code"] == 0
        assert report["gate"]["endpoints"]["candidate"]["pass_rate"] == 1.0
    else:
        assert rule in {issue["rule"] for issue in issues}
        assert report["gate"]["exit_code"] == 1
        if rule == "fail_on_critical_tag":
            assert report["gate"]["endpoints"]["candidate"]["pass_rate"] == 0.0


def test_sample_rate_threshold_rounding_boundaries() -> None:
    assert rounded_sample_rate(2, 3) == 0.67
    assert rounded_sample_rate(1, 3) == 0.33
    assert sample_rate_meets(2, 3, 0.67)
    assert not sample_rate_meets(2, 3, 0.68)
    assert not sample_rate_meets(1, 3, 0.67)
    assert sample_rate_meets(3, 3, 1.0)
    assert not sample_rate_meets(2, 3, 1.0)
    assert not sample_rate_meets(998, 1000, 0.999)
    assert sample_rate_meets(999, 1000, 0.999)


def test_sample_rate_helpers_and_critical_acceptance() -> None:
    thresholds = Thresholds(min_sample_pass_rate=0.5)
    normal = Case.model_validate(case("normal"))
    critical = Case.model_validate(case("critical", tags=["critical"]))

    assert rounded_sample_rate(1, 0) == 0.0
    assert not sample_rate_meets(1, 0, 0.0)
    assert case_accepted("flaky", 2, 3, normal, thresholds)
    assert not case_accepted("flaky", 2, 3, critical, thresholds)
    assert case_accepted("pass", 3, 3, critical, thresholds)
    assert not case_accepted("fail", 0, 3, normal, thresholds)


@pytest.mark.parametrize(
    ("fail_on_critical", "exit_code", "rule"),
    [(False, 0, None), (True, 1, "fail_on_critical_tag")],
)
def test_critical_flaky_is_never_accepted_by_sample_ratio(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    fail_on_critical: bool,
    exit_code: int,
    rule: str | None,
) -> None:
    document: dict[str, Any] = {
        "version": 1,
        "defaults": {"concurrency": 1, "samples": 3},
        "endpoints": [endpoint("candidate")],
        "cases": [
            case("critical-case", tags=["critical"]),
            case("stable-case", samples=1),
        ],
        "thresholds": {
            "min_pass_rate": 0.5,
            "min_sample_pass_rate": 0.67,
            "fail_on_critical_tag": fail_on_critical,
        },
    }
    replies = iter(["OK", "NO", "OK"])

    def respond(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        content = body["messages"][-1]["content"]
        return completion(next(replies) if content == "critical-case" else "OK")

    result = invoke_run(tmp_path, monkeypatch, document, respond, "--format", "json")

    assert result.exit_code == exit_code
    report = json.loads(result.stdout)
    assert report["results"][0]["status"] == "flaky"
    assert report["gate"]["endpoints"]["candidate"]["pass_rate"] == 0.5
    if rule is None:
        assert report["gate"]["issues"] == []
    else:
        assert rule in {issue["rule"] for issue in report["gate"]["issues"]}


def test_baseline_accumulates_samples_and_keeps_ordered_output_digests(
    tmp_path: Path,
) -> None:
    config = GateConfig.model_validate(
        {
            "version": 1,
            "defaults": {"samples": 3},
            "endpoints": [endpoint("candidate", price_per_1k_input=1.0, price_per_1k_output=2.0)],
            "cases": [case("case-1")],
            "thresholds": {"min_sample_pass_rate": 0.67},
        }
    )
    result = sampled_result(
        "case-1",
        "candidate",
        ["OK", "NO", "OK"],
        [100.0, 300.0, 200.0],
        [(10, 5), (10, 5), (10, 5)],
        [True, False, True],
    )
    snapshot = build_baseline(config, [result], created_at=datetime(2026, 12, 17, tzinfo=UTC))
    endpoint_record = snapshot.endpoints["candidate"]
    record = endpoint_record.cases["case-1"]

    assert endpoint_record.pass_rate == 1.0
    assert endpoint_record.p95_latency_ms == 300.0
    assert endpoint_record.total_cost_usd == 0.06
    assert record.status == "flaky"
    assert (record.sample_count, record.passed_samples) == (3, 2)
    assert record.latency_ms == 200.0
    assert record.tokens.model_dump() == {"input": 30, "output": 15}
    assert record.cost_usd == 0.06
    assert record.samples is not None
    assert [sample.status for sample in record.samples] == ["pass", "fail", "pass"]
    assert [sample.latency_ms for sample in record.samples] == [100.0, 300.0, 200.0]
    expected_digests = [output_digest(text) for text in ("OK", "NO", "OK")]
    assert [sample.output_digest for sample in record.samples] == expected_digests
    assert record.output_digest == combine_output_digests(expected_digests)
    assert record.output_digest != combine_output_digests(
        [expected_digests[0], expected_digests[2], expected_digests[1]]
    )

    path = tmp_path / "sampled.baseline.json"
    write_baseline(path, snapshot)
    assert load_baseline(path) == snapshot
    raw = json.loads(path.read_text(encoding="utf-8"))
    raw_case = raw["endpoints"]["candidate"]["cases"]["case-1"]
    assert (raw_case["sample_count"], raw_case["passed_samples"]) == (3, 2)
    assert len(raw_case["samples"]) == 3

    missing_tokens = sampled_result(
        "case-1",
        "candidate",
        ["OK", "NO", "OK"],
        [100.0, 300.0, 200.0],
        [(10, 5), (None, 5), (10, 5)],
        [True, False, True],
    )
    missing_snapshot = build_baseline(config, [missing_tokens])
    missing_record = missing_snapshot.endpoints["candidate"].cases["case-1"]
    assert missing_record.tokens.model_dump() == {"input": None, "output": 15}
    assert missing_record.cost_usd is None
    assert missing_snapshot.endpoints["candidate"].total_cost_usd is None


def test_p95_latency_uses_all_samples_not_case_means() -> None:
    config = GateConfig.model_validate(
        {
            "version": 1,
            "defaults": {"samples": 20},
            "endpoints": [endpoint("candidate")],
            "cases": [case("case-1")],
        }
    )
    latencies = [float(value) for value in range(1, 21)]
    result = sampled_result(
        "case-1",
        "candidate",
        ["OK"] * 20,
        latencies,
        [(1, 0)] * 20,
        [True] * 20,
    )

    snapshot = build_baseline(config, [result])

    assert snapshot.endpoints["candidate"].p95_latency_ms == 19.0
    assert snapshot.endpoints["candidate"].cases["case-1"].latency_ms == 10.5


def test_single_sample_baseline_keeps_v1_fields_and_output_digest(tmp_path: Path) -> None:
    config = load_config(EXAMPLES / "gate.yaml")
    endpoint_name = config.endpoints[0].name
    results = [
        CaseResult(
            ExecutionResult(
                item.id,
                endpoint_name,
                1,
                20.0,
                Completion(f"synthetic-{item.id}", 5, 0),
                None,
            ),
            item.expect,
            assertion=AssertionResult(True),
        )
        for item in config.cases
    ]
    snapshot = build_baseline(config, results)

    for case_id, record in snapshot.endpoints[endpoint_name].cases.items():
        assert record.sample_count is None
        assert record.passed_samples is None
        assert record.samples is None
        assert record.output_digest == output_digest(f"synthetic-{case_id}")

    path = tmp_path / "baseline.json"
    write_baseline(path, snapshot)
    raw = path.read_text(encoding="utf-8")
    assert "sample_count" not in raw
    assert "passed_samples" not in raw
    assert '"samples"' not in raw
    legacy = Baseline.model_validate(json.loads(raw))
    assert legacy == snapshot
    assert len(legacy.endpoints[endpoint_name].cases) == len(config.cases)


def test_sampled_baseline_rejects_inconsistent_metadata(tmp_path: Path) -> None:
    config = GateConfig.model_validate(
        {
            "version": 1,
            "defaults": {"samples": 3},
            "endpoints": [endpoint("candidate")],
            "cases": [case("case-1")],
            "thresholds": {"min_sample_pass_rate": 0.67},
        }
    )
    snapshot = build_baseline(
        config,
        [
            sampled_result(
                "case-1",
                "candidate",
                ["OK", "NO", "OK"],
                [10.0, 20.0, 30.0],
                [(1, 0)] * 3,
                [True, False, True],
            )
        ],
    )
    valid = snapshot.model_dump(mode="json")
    mutations: list[Callable[[dict[str, Any]], None]] = [
        lambda doc: doc["endpoints"]["candidate"]["cases"]["case-1"].update(sample_count=2),
        lambda doc: doc["endpoints"]["candidate"]["cases"]["case-1"].update(passed_samples=3),
        lambda doc: doc["endpoints"]["candidate"]["cases"]["case-1"].update(status="pass"),
        lambda doc: doc["endpoints"]["candidate"]["cases"]["case-1"].update(
            output_digest="sha256:" + "0" * 64
        ),
        lambda doc: doc["endpoints"]["candidate"]["cases"]["case-1"].pop("samples"),
        lambda doc: doc["endpoints"]["candidate"]["cases"]["case-1"].update(samples=[]),
    ]

    for index, mutate in enumerate(mutations):
        document = deepcopy(valid)
        mutate(document)
        path = tmp_path / f"invalid-{index}.json"
        path.write_text(json.dumps(document), encoding="utf-8")
        with pytest.raises((BaselineError, ValidationError)):
            load_baseline(path)

    legacy_like = deepcopy(valid)
    legacy_like["endpoints"]["candidate"]["cases"]["case-1"] = {
        "status": "flaky",
        "latency_ms": 20.0,
        "tokens": {"input": 3, "output": 0},
        "cost_usd": None,
        "output_digest": valid["endpoints"]["candidate"]["cases"]["case-1"]["output_digest"],
    }
    with pytest.raises(ValidationError):
        Baseline.model_validate(legacy_like)


def test_baseline_rejects_sample_count_mismatch() -> None:
    config = GateConfig.model_validate(
        {
            "version": 1,
            "defaults": {"samples": 2},
            "endpoints": [endpoint("candidate")],
            "cases": [case("case-1")],
        }
    )
    result = sampled_result(
        "case-1",
        "candidate",
        ["OK", "OK", "OK"],
        [10.0, 20.0, 30.0],
        [(1, 0)] * 3,
        [True, True, True],
    )

    with pytest.raises(BaselineError, match="样本数 3 与配置 2 不一致"):
        build_baseline(config, [result])


@pytest.mark.asyncio
async def test_all_report_formats_show_sampling_flaky_and_failure_details() -> None:
    config = GateConfig.model_validate(
        {
            "version": 1,
            "defaults": {"concurrency": 1, "samples": 3},
            "endpoints": [endpoint("candidate")],
            "cases": [case("case-1")],
        }
    )
    replies = iter(["OK", "SECRET-RAW", "OK"])

    async def respond(request: httpx.Request) -> httpx.Response:
        return completion(next(replies), 5, 0)

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        results = await evaluate(client, config)
    gate = evaluate_gate(config, results)
    reports = {
        output_format: render_results(results, output_format, gate=gate)
        for output_format in OutputFormat
    }

    assert all("SECRET-RAW" not in report for report in reports.values())
    terminal = reports[OutputFormat.TEXT]
    markdown = reports[OutputFormat.MARKDOWN]
    assert "FLAKY 'candidate' / 'case-1'" in terminal
    assert "（样本 2/3 通过）" in terminal
    assert "通过 0 | 不稳定 1 | 失败 0 | 错误 0" in terminal
    assert "失败样本：样本 2/3" in terminal
    assert "通过 0 · 不稳定 1 · 失败 0 · 错误 0" in markdown
    assert "| 端点 | 用例 | 状态 | 通过样本 | 耗时（ms，均值） | 说明 |" in markdown
    assert "| candidate | case-1 | FLAKY | 2/3 |" in markdown
    assert "失败样本：样本 2/3" in markdown

    document = json.loads(reports[OutputFormat.JSON])
    assert document["summary"] == {"pass": 0, "flaky": 1, "fail": 0, "error": 0}
    (case_result,) = document["results"]
    assert case_result["status"] == "flaky"
    assert (case_result["sample_count"], case_result["passed_samples"]) == (3, 2)
    assert case_result["tokens"] == {"input": 15, "output": 0}
    assert case_result["sample_pass_rate"] == pytest.approx(2 / 3)
    assert [sample["sample"] for sample in case_result["samples"]] == [1, 2, 3]
    assert [sample["status"] for sample in case_result["samples"]] == ["pass", "fail", "pass"]
    assert "合成断言失败" not in json.dumps(case_result)
    assert "回复与期望文本不完全一致" in case_result["samples"][1]["reason"]
    assert document["gate"]["exit_code"] == 1
    assert "min_sample_pass_rate" in {issue["rule"] for issue in document["gate"]["issues"]}

    suite = fromstring(reports[OutputFormat.JUNIT])
    properties = {
        item.get("name"): item.get("value") for item in suite.findall("properties/property")
    }
    assert properties["promptbarrier.cases.flaky"] == "1"
    assert properties["promptbarrier.samples.total"] == "3"
    assert properties["promptbarrier.samples.passed"] == "2"
    assert properties["promptbarrier.exit_code"] == "1"
    testcase = suite.find("testcase[@name='case-1']")
    assert testcase is not None
    assert (testcase.get("sample_count"), testcase.get("passed_samples")) == ("3", "2")
    assert testcase.find("failure") is None
    diagnostic = testcase.findtext("system-out") or ""
    assert "样本 2/3 通过（FLAKY）" in diagnostic
    assert "失败样本：样本 2/3" in diagnostic
    gate_cases = suite.findall("testcase[@classname='promptbarrier.gate']")
    assert any("min_sample_pass_rate" in (gate_case.get("name") or "") for gate_case in gate_cases)
    assert "样本通过 2/3" in (suite.findtext("system-out") or "")


def test_baseline_update_and_run_use_sampling_metadata(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    document: dict[str, Any] = {
        "version": 1,
        "defaults": {"concurrency": 1, "samples": 3},
        "endpoints": [endpoint("candidate")],
        "cases": [case("case-1")],
        "thresholds": {"min_sample_pass_rate": 0.67, "fail_on_critical_tag": True},
    }
    path = tmp_path / "gate.yaml"
    path.write_text(yaml.safe_dump(document, allow_unicode=True), encoding="utf-8")
    state = {"fail": False, "counter": 0}

    def respond(request: httpx.Request) -> httpx.Response:
        state["counter"] += 1
        if state["fail"] and state["counter"] == 2:
            return httpx.Response(403)
        return completion("NO" if state["counter"] % 3 == 2 else "OK")

    monkeypatch.setattr(
        cli,
        "AsyncClient",
        lambda: httpx.AsyncClient(transport=httpx.MockTransport(respond)),
    )
    runner = CliRunner()
    created = runner.invoke(cli.app, ["baseline", "update", "--config", str(path)])

    assert created.exit_code == 0, created.output
    assert "已写入基线" in created.stdout
    assert "样本 2/3 通过" in created.stdout
    assert "不稳定 1" in created.stdout
    baseline_path = tmp_path / "gate.baseline.json"
    raw = json.loads(baseline_path.read_text(encoding="utf-8"))
    raw_case = raw["endpoints"]["candidate"]["cases"]["case-1"]
    assert raw_case["status"] == "flaky"
    assert (raw_case["sample_count"], raw_case["passed_samples"]) == (3, 2)
    assert len(raw_case["samples"]) == 3
    assert raw["endpoints"]["candidate"]["pass_rate"] == 1.0
    original_baseline = baseline_path.read_bytes()

    state["counter"] = 0
    rerun = runner.invoke(cli.app, ["run", "--config", str(path), "--format", "json"])
    assert rerun.exit_code == 0, rerun.output
    rerun_report = json.loads(rerun.stdout)
    assert rerun_report["results"][0]["status"] == "flaky"
    comparison = rerun_report["gate"]["comparison"]["endpoints"]["candidate"]["cases"]["case-1"]
    assert comparison["output_changed"] is False
    assert comparison["current"]["status"] == comparison["baseline"]["status"] == "flaky"
    assert comparison["current"]["sample_count"] == comparison["baseline"]["sample_count"] == 3
    assert comparison["current"]["passed_samples"] == comparison["baseline"]["passed_samples"] == 2
    assert comparison["current"]["tokens"] == comparison["baseline"]["tokens"]

    state["counter"] = 0
    state["fail"] = True
    failed = runner.invoke(
        cli.app, ["baseline", "update", "--config", str(path), "--reason", "失败保护"]
    )
    assert failed.exit_code == 3
    assert "HTTP 403" in failed.stderr
    assert "样本 2/3 执行失败" in failed.stderr
    assert baseline_path.read_bytes() == original_baseline


@pytest.mark.parametrize(
    ("tags", "exit_code"),
    [([], 0), (["critical"], 1)],
)
def test_github_action_reports_sampling_and_blocks_critical_flakiness(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    tags: list[str],
    exit_code: int,
) -> None:
    run_dir = tmp_path / f"run-{exit_code}"
    run_dir.mkdir()
    config_path = run_dir / "gate.yaml"
    config_path.write_text(
        yaml.safe_dump(
            {
                "version": 1,
                "defaults": {"concurrency": 1, "samples": 3},
                "endpoints": [endpoint("candidate")],
                "cases": [case("case-1", tags=tags)],
                "thresholds": {
                    "min_pass_rate": 0,
                    "min_sample_pass_rate": 0.67,
                    "fail_on_critical_tag": True,
                },
            },
            allow_unicode=True,
        ),
        encoding="utf-8",
    )
    output = run_dir / "output"
    summary = run_dir / "summary"
    output.write_text("", encoding="utf-8")
    summary.write_text("", encoding="utf-8")
    for name, value in {
        "PROMPTBARRIER_CONFIG": str(config_path),
        "PROMPTBARRIER_ENDPOINTS": "",
        "PROMPTBARRIER_REQUIRE_BASELINE": "false",
        "GITHUB_OUTPUT": str(output),
        "GITHUB_STEP_SUMMARY": str(summary),
        "RUNNER_TEMP": str(run_dir),
    }.items():
        monkeypatch.setenv(name, value)
    replies = iter(["OK", "SYNTHETIC-FAIL", "OK"])

    def respond(request: httpx.Request) -> httpx.Response:
        return completion(next(replies))

    monkeypatch.setattr(
        github_action,
        "AsyncClient",
        lambda: httpx.AsyncClient(transport=httpx.MockTransport(respond)),
    )
    github_action.main()

    outputs = dict(line.split("=", 1) for line in output.read_text(encoding="utf-8").splitlines())
    report = summary.read_text(encoding="utf-8")
    assert outputs["exit-code"] == str(exit_code)
    assert "FLAKY" in report and "2/3" in report and "不稳定 1" in report
    assert "SYNTHETIC-FAIL" not in report
    if exit_code == 1:
        assert "fail_on_critical_tag" in unescape(report)
        assert "门禁退出码 `1`" in report
    else:
        assert "门禁退出码 `0`" in report
