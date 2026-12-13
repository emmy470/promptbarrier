import json
import re
from codecs import BOM_UTF8
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from pathlib import Path
from threading import Barrier, Lock
from typing import Any

import httpx
import pytest
import yaml

from promptbarrier.assertions import AssertionResult
from promptbarrier.baseline import store
from promptbarrier.baseline.store import (
    BaselineError,
    build_baseline,
    cases_digest,
    load_baseline,
    output_digest,
    write_baseline,
)
from promptbarrier.config import load_config
from promptbarrier.models import Baseline, GateConfig
from promptbarrier.runner.evaluation import CaseResult, evaluate
from promptbarrier.runner.executor import ExecutionError, ExecutionResult
from promptbarrier.runner.providers import Completion

EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "gate.yaml"
CREATED_AT = datetime(2026, 12, 8, 12, tzinfo=UTC)


@pytest.fixture
def config() -> GateConfig:
    return load_config(EXAMPLE)


def case_result(
    endpoint: str, case_id: str, completion: Completion, latency_ms: float, *, passed: bool = True
) -> CaseResult:
    return CaseResult(
        ExecutionResult(case_id, endpoint, 1, latency_ms, completion, None),
        "pass",
        assertion=AssertionResult(passed),
    )


@pytest.fixture
def results(config: GateConfig) -> list[CaseResult]:
    endpoint = config.endpoints[0].name
    first, second = config.cases
    return [
        case_result(endpoint, first.id, Completion("synthetic-order-reply", 62, 48), 110.0),
        case_result(
            endpoint, second.id, Completion("synthetic-refund-reply", 0, 0), 140.0, passed=False
        ),
    ]


@pytest.fixture
def baseline(config: GateConfig, results: list[CaseResult]) -> Baseline:
    return build_baseline(config, results, created_at=CREATED_AT)


def with_prices(config: GateConfig, input_price: float, output_price: float) -> GateConfig:
    endpoint = config.endpoints[0].model_copy(
        update={"price_per_1k_input": input_price, "price_per_1k_output": output_price}
    )
    return config.model_copy(update={"endpoints": [endpoint]})


def test_case_fingerprint_ignores_yaml_format_case_order_and_tag_order(
    tmp_path: Path, config: GateConfig
) -> None:
    document = config.model_dump(mode="json", by_alias=True, exclude_defaults=True)
    document["cases"][0]["tags"] = ["critical", "json", "critical"]
    document["cases"].reverse()
    path = tmp_path / "equivalent.yaml"
    path.write_text("# Synthetic equivalent config\n" + yaml.safe_dump(document), encoding="utf-8")

    assert cases_digest(config.cases) == cases_digest(load_config(path).cases)
    assert re.fullmatch(r"sha256:[a-f0-9]{64}", cases_digest(config.cases))


def test_existing_inline_content_fingerprint_remains_v1_compatible(
    config: GateConfig,
) -> None:
    assert cases_digest(config.cases) == (
        "sha256:e5f2a161e8a6040098b9969f51c7d75f2f3bfcdd0a08ad0d178f2849a3f41e7d"
    )


def test_file_reference_and_source_text_both_change_case_fingerprint(
    tmp_path: Path, config: GateConfig
) -> None:
    document = config.model_dump(mode="json", by_alias=True)
    first_message = document["cases"][0]["input"]["messages"][0]
    content = first_message.pop("content")
    first_message["content_file"] = "prompts/system.md"
    prompts = tmp_path / "prompts"
    prompts.mkdir()
    (prompts / "system.md").write_text(content, encoding="utf-8")
    path = tmp_path / "gate.yaml"
    path.write_text(yaml.safe_dump(document, allow_unicode=True), encoding="utf-8")

    referenced = load_config(path)
    referenced_digest = cases_digest(referenced.cases)
    assert referenced.cases[0].input.messages[0].content == content
    assert referenced_digest != cases_digest(config.cases)

    (prompts / "system.md").write_text(content + "\n", encoding="utf-8")
    changed_content_digest = cases_digest(load_config(path).cases)
    assert changed_content_digest != referenced_digest

    (prompts / "system.md").write_text(content, encoding="utf-8")
    (prompts / "copy.md").write_text(content, encoding="utf-8")
    document["cases"][0]["input"]["messages"][0]["content_file"] = "prompts/copy.md"
    path.write_text(yaml.safe_dump(document, allow_unicode=True), encoding="utf-8")
    changed_reference_digest = cases_digest(load_config(path).cases)
    assert changed_reference_digest not in {referenced_digest, changed_content_digest}


@pytest.mark.parametrize(
    ("field", "value"),
    [("description", "新说明"), ("tags", ["json"]), ("weight", 4), ("expect", "fail")],
)
def test_case_fingerprint_includes_declared_case_fields(
    config: GateConfig, field: str, value: object
) -> None:
    first, second = config.cases
    changed = first.model_copy(update={field: value})

    assert cases_digest([changed, second]) != cases_digest(config.cases)


def test_case_fingerprint_changes_with_message_order_prompt_whitespace_or_assertion(
    config: GateConfig,
) -> None:
    first, second = config.cases
    messages = first.input.messages
    reordered = first.input.model_copy(update={"messages": list(reversed(messages))})
    changed_message = messages[-1].model_copy(update={"content": messages[-1].content + "\n"})
    changed_input = first.input.model_copy(update={"messages": [*messages[:-1], changed_message]})
    changed_assertion = second.assertion.model_copy(update={"value": "14 天"})
    digest = cases_digest(config.cases)

    assert cases_digest([first.model_copy(update={"input": reordered}), second]) != digest
    assert cases_digest([first.model_copy(update={"input": changed_input}), second]) != digest
    assert (
        cases_digest([first, second.model_copy(update={"assertion": changed_assertion})]) != digest
    )


def test_output_fingerprint_hashes_original_utf8() -> None:
    text = " 模拟回复\r\n"
    assert output_digest(text) == f"sha256:{sha256(text.encode('utf-8')).hexdigest()}"
    assert output_digest(text) != output_digest(text.strip())


def test_builds_weighted_metrics_and_token_costs(
    config: GateConfig, results: list[CaseResult]
) -> None:
    snapshot = build_baseline(with_prices(config, 0.002, 0.008), reversed(results))
    endpoint = snapshot.endpoints[config.endpoints[0].name]
    first, second = endpoint.cases.values()

    assert list(endpoint.cases) == sorted(case.id for case in config.cases)
    assert endpoint.pass_rate == 0.75
    assert endpoint.p95_latency_ms == 140.0
    assert first.status == "pass" and first.tokens.model_dump() == {"input": 62, "output": 48}
    assert first.cost_usd == endpoint.total_cost_usd == 0.000508
    assert first.output_digest == output_digest("synthetic-order-reply")
    assert second.status == "fail" and second.cost_usd == 0.0
    assert second.tokens.model_dump() == {"input": 0, "output": 0}
    assert snapshot.created_at.tzinfo is not None


def test_p95_uses_the_nearest_rank(config: GateConfig) -> None:
    cases = [
        config.cases[0].model_copy(update={"id": f"synthetic-{index:02d}"}) for index in range(20)
    ]
    scoped = config.model_copy(update={"cases": cases})
    endpoint = config.endpoints[0].name
    run = [
        case_result(endpoint, case.id, Completion("ok"), float(index))
        for index, case in enumerate(cases, start=1)
    ]

    assert build_baseline(scoped, run).endpoints[endpoint].p95_latency_ms == 19.0


def test_rounds_endpoint_cost_from_unrounded_case_amounts(config: GateConfig) -> None:
    run = [
        case_result(config.endpoints[0].name, case.id, Completion("ok", 1, 0), 10.0)
        for case in config.cases
    ]
    snapshot = build_baseline(with_prices(config, 0.0005, 0.0), run)
    endpoint = next(iter(snapshot.endpoints.values()))

    assert [case.cost_usd for case in endpoint.cases.values()] == [0.000001, 0.000001]
    assert endpoint.total_cost_usd == 0.000001


def test_missing_usage_or_pricing_keeps_cost_unknown(
    config: GateConfig, results: list[CaseResult], baseline: Baseline
) -> None:
    endpoint = config.endpoints[0].name
    assert baseline.endpoints[endpoint].total_cost_usd is None
    assert all(case.cost_usd is None for case in baseline.endpoints[endpoint].cases.values())

    first, second = results
    missing_usage = replace(
        first, execution=replace(first.execution, completion=Completion("ok", None, 8))
    )
    snapshot = build_baseline(with_prices(config, 0.002, 0.008), [missing_usage, second])
    assert snapshot.endpoints[endpoint].cases[first.execution.case_id].tokens.input is None
    assert snapshot.endpoints[endpoint].total_cost_usd is None


def test_cost_overflow_is_reported_without_writing_invalid_numbers(
    config: GateConfig, results: list[CaseResult]
) -> None:
    first, second = results
    large_usage = replace(
        first, execution=replace(first.execution, completion=Completion("ok", 2000, 0))
    )
    with pytest.raises(BaselineError, match="费用超出"):
        build_baseline(with_prices(config, 1e308, 1e308), [large_usage, second])


def test_rejects_incomplete_duplicate_or_out_of_scope_results(
    config: GateConfig, results: list[CaseResult]
) -> None:
    first, second = results
    outside = replace(second, execution=replace(second.execution, endpoint_name="unknown"))
    with pytest.raises(BaselineError, match="缺少.*refund-policy-mentions-window"):
        build_baseline(config, [first])
    with pytest.raises(BaselineError, match="结果重复"):
        build_baseline(config, [*results, first])
    with pytest.raises(BaselineError, match="超出配置范围"):
        build_baseline(config, [*results, outside])


def test_does_not_record_execution_errors_as_baseline_cases(
    config: GateConfig, results: list[CaseResult]
) -> None:
    first, second = results
    aborted = replace(second, assertion=None, error=ExecutionError("timeout", "synthetic timeout"))

    with pytest.raises(BaselineError, match="缺少有效评测结果"):
        build_baseline(config, [first, aborted])


def test_writes_replaces_and_reads_a_baseline(tmp_path: Path, baseline: Baseline) -> None:
    path = tmp_path / "基线.json"
    assert load_baseline(path) is None

    write_baseline(path, baseline)
    assert load_baseline(str(path)) == baseline
    raw = path.read_bytes()
    assert raw.endswith(b"\n") and not raw.startswith(BOM_UTF8)
    assert b"synthetic-order-reply" not in raw
    assert json.loads(raw)["version"] == 1

    updated = baseline.model_copy(update={"created_at": CREATED_AT + timedelta(seconds=1)})
    write_baseline(str(path), updated)
    assert load_baseline(path) == updated
    assert list(tmp_path.iterdir()) == [path]


def test_loads_bom_and_the_offset_in_an_existing_baseline(
    tmp_path: Path, baseline: Baseline
) -> None:
    document = baseline.model_dump(mode="json")
    document["created_at"] = "2026-12-08T20:00:00+08:00"
    path = tmp_path / "gate.baseline.json"
    path.write_bytes(BOM_UTF8 + json.dumps(document).encode("utf-8"))

    loaded = load_baseline(path)

    assert loaded == baseline
    assert loaded is not None and loaded.created_at.utcoffset() == timedelta(hours=8)


def test_reports_io_errors_when_the_baseline_path_is_a_directory(tmp_path: Path) -> None:
    with pytest.raises(BaselineError, match="无法读取基线"):
        load_baseline(tmp_path)


@pytest.mark.parametrize(
    ("raw", "message"),
    [
        (b"\xff\xff", "UTF-8"),
        (b'{"version":', "JSON 格式无效"),
        (b'{"version": 1, "version": 2}', "JSON 格式无效"),
        (b'{"version": NaN}', "JSON 格式无效"),
    ],
)
def test_rejects_malformed_baseline_files(tmp_path: Path, raw: bytes, message: str) -> None:
    path = tmp_path / "invalid.json"
    path.write_bytes(raw)

    with pytest.raises(BaselineError, match=message):
        load_baseline(path)


@pytest.mark.parametrize(
    ("field_path", "value"),
    [
        (("version",), 2),
        (("version",), True),
        (("created_at",), "2026-12-08T12:00:00"),
        (("cases_digest",), "synthetic-invalid-digest"),
        (("reason",), "  "),
        (("endpoints", "local-demo", "pass_rate"), 2.0),
        (("endpoints", "local-demo", "cases", "order-summary-valid-json", "tokens", "input"), -1),
    ],
)
def test_reports_invalid_baseline_field_paths_without_echoing_input(
    tmp_path: Path, baseline: Baseline, field_path: tuple[str, ...], value: Any
) -> None:
    document = baseline.model_dump(mode="json")
    target = document
    for part in field_path[:-1]:
        target = target[part]
    target[field_path[-1]] = value
    path = tmp_path / "bad-field.json"
    path.write_text(json.dumps(document), encoding="utf-8")

    with pytest.raises(BaselineError, match=re.escape(".".join(field_path))) as caught:
        load_baseline(path)

    assert "synthetic-invalid-digest" not in str(caught.value)


def test_invalid_mutated_baseline_cannot_replace_a_valid_file(
    tmp_path: Path, baseline: Baseline
) -> None:
    path = tmp_path / "gate.baseline.json"
    write_baseline(path, baseline)
    original = path.read_bytes()
    invalid = baseline.model_copy(update={"endpoints": {}})

    with pytest.raises(BaselineError, match="endpoints"):
        write_baseline(path, invalid)

    assert path.read_bytes() == original
    assert list(tmp_path.iterdir()) == [path]


@pytest.mark.parametrize("step", ["fsync", "replace"])
def test_write_failure_preserves_existing_baseline_and_cleans_staging_file(
    tmp_path: Path, baseline: Baseline, step: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "gate.baseline.json"
    write_baseline(path, baseline)
    original = path.read_bytes()
    updated = baseline.model_copy(update={"created_at": CREATED_AT + timedelta(seconds=1)})

    def fail_fsync(descriptor: int) -> None:
        raise OSError("synthetic flush failure")

    def fail_replace(staged: Path, destination: Path) -> None:
        assert staged.parent == destination.parent == path.parent
        assert load_baseline(staged) == updated
        assert destination.read_bytes() == original
        raise PermissionError("synthetic replace failure")

    monkeypatch.setattr(store.os, step, fail_fsync if step == "fsync" else fail_replace)
    with pytest.raises(BaselineError, match="无法写入"):
        write_baseline(path, updated)

    assert path.read_bytes() == original
    assert load_baseline(path) == baseline
    assert list(tmp_path.iterdir()) == [path]


def test_parallel_writers_stage_independently(
    tmp_path: Path, baseline: Baseline, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "gate.baseline.json"
    write_baseline(path, baseline)
    updated = [
        baseline.model_copy(update={"created_at": CREATED_AT + timedelta(seconds=i)})
        for i in (1, 2)
    ]
    replace_file = store.os.replace
    barrier = Barrier(2)
    lock = Lock()
    staged_paths: list[Path] = []

    def replace_after_both_writes(staged: Path, destination: Path) -> None:
        with lock:
            staged_paths.append(staged)
        barrier.wait(timeout=10)
        with lock:
            replace_file(staged, destination)

    monkeypatch.setattr(store.os, "replace", replace_after_both_writes)
    with ThreadPoolExecutor(max_workers=2) as executor:
        jobs = [executor.submit(write_baseline, path, snapshot) for snapshot in updated]
        for job in jobs:
            job.result(timeout=15)

    assert len(set(staged_paths)) == 2
    assert load_baseline(path) in updated
    assert list(tmp_path.iterdir()) == [path]


@pytest.mark.asyncio
async def test_fingerprints_stay_stable_across_two_evaluations(
    tmp_path: Path, config: GateConfig
) -> None:
    first, second = config.cases
    mock_outputs = {
        first.input.messages[-1].content: '{"order_id":"DEMO-001","total":199.5}',
        second.input.messages[-1].content: "演示退款窗口为 7 天。",
    }

    def respond(request: httpx.Request) -> httpx.Response:
        prompt = json.loads(request.content)["messages"][-1]["content"]
        return httpx.Response(
            200, json={"choices": [{"message": {"content": mock_outputs[prompt]}}]}
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        earlier = build_baseline(config, await evaluate(client, config), created_at=CREATED_AT)
        later = build_baseline(
            config, await evaluate(client, config), created_at=CREATED_AT + timedelta(seconds=1)
        )

    assert earlier.created_at != later.created_at
    assert earlier.cases_digest == later.cases_digest
    earlier_cases = earlier.endpoints[config.endpoints[0].name].cases
    later_cases = later.endpoints[config.endpoints[0].name].cases
    for case_id in earlier_cases:
        assert earlier_cases[case_id].status == later_cases[case_id].status == "pass"
        assert earlier_cases[case_id].output_digest == later_cases[case_id].output_digest
    path = tmp_path / "gate.baseline.json"
    write_baseline(path, later)
    assert load_baseline(path) == later
    assert "DEMO-001" not in path.read_text(encoding="utf-8")
