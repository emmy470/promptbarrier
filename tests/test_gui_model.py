from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from xml.etree.ElementTree import fromstring

import httpx
import pytest
import yaml

from promptbarrier.assertions import AssertionResult
from promptbarrier.baseline.diff import (
    BaselineDiff,
    CaseDiff,
    EndpointDiff,
    EndpointMetrics,
    GateIssue,
    GateResult,
)
from promptbarrier.baseline.store import load_baseline
from promptbarrier.config import ConfigError, load_config
from promptbarrier.gui_model import (
    ApiKeyStatus,
    GuiController,
    api_key_statuses,
    baseline_comparison_text,
    build_case_detail,
    build_case_rows,
    build_gate_issues,
    case_cost_usd,
    format_api_key_summary,
)
from promptbarrier.models import (
    BaselineCase,
    BaselineSample,
    BaselineTokens,
    combine_output_digests,
)
from promptbarrier.report import OutputFormat
from promptbarrier.runner.evaluation import (
    AssertionOutcome,
    CaseResult,
    SampleResult,
)
from promptbarrier.runner.executor import ExecutionError, ExecutionResult
from promptbarrier.runner.providers import Completion

ZERO_DIGEST = "sha256:" + "0" * 64
ONE_DIGEST = "sha256:" + "1" * 64


def endpoint_document(
    name: str = "candidate",
    *,
    api_key_env: str | None = None,
    price: float | None = 0.001,
) -> dict[str, Any]:
    endpoint: dict[str, Any] = {
        "name": name,
        "provider": "openai-compatible",
        "base_url": f"https://{name}.example.test/v1",
        "model": "synthetic-model",
    }
    if api_key_env is not None:
        endpoint["api_key_env"] = api_key_env
    if price is not None:
        endpoint["price_per_1k_input"] = price
        endpoint["price_per_1k_output"] = 0.0
    return endpoint


def default_cases() -> list[dict[str, Any]]:
    return [
        {
            "id": "basic",
            "description": "基础用例",
            "tags": ["smoke"],
            "input": {"messages": [{"role": "user", "content": "basic"}]},
            "assert": {"type": "exact", "value": "OK"},
        },
        {
            "id": "multi",
            "description": "多断言用例",
            "tags": ["detail"],
            "weight": 2,
            "input": {"messages": [{"role": "user", "content": "multi"}]},
            "assert": [
                {"type": "contains", "value": "OK"},
                {"type": "not_regex", "value": "BAD"},
            ],
        },
    ]


def write_gate(
    path: Path,
    *,
    api_key_env: str | None = None,
    price: float | None = 0.001,
    baseline: str | None = None,
    cases: list[dict[str, Any]] | None = None,
) -> Path:
    document: dict[str, Any] = {
        "version": 1,
        "defaults": {"concurrency": 1},
        "endpoints": [endpoint_document(api_key_env=api_key_env, price=price)],
        "cases": cases if cases is not None else default_cases(),
    }
    if baseline is not None:
        document["baseline"] = baseline
    path.write_text(
        yaml.safe_dump(document, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )
    return path


def install_http(
    monkeypatch: pytest.MonkeyPatch,
    replies: dict[str, str],
    *,
    status: int = 200,
    calls: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    recorded = calls if calls is not None else []

    def respond(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)
        recorded.append(payload)
        if status != 200:
            return httpx.Response(status, text="synthetic failure")
        user_text = str(payload["messages"][-1]["content"])
        reply = replies.get(user_text, "OK")
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": reply}}],
                "usage": {"prompt_tokens": 10, "completion_tokens": 2},
            },
        )

    monkeypatch.setattr(
        "promptbarrier.gui_model.AsyncClient",
        lambda: httpx.AsyncClient(transport=httpx.MockTransport(respond)),
    )
    return recorded


def baseline_case(
    status: str = "pass",
    *,
    latency_ms: float = 100.0,
    cost_usd: float | None = 0.001,
    multi: bool = False,
) -> BaselineCase:
    if multi:
        samples = [
            BaselineSample(status="pass", latency_ms=90, output_digest=ZERO_DIGEST),
            BaselineSample(status="fail", latency_ms=110, output_digest=ONE_DIGEST),
        ]
        return BaselineCase(
            status="flaky",
            latency_ms=latency_ms,
            tokens=BaselineTokens(input=10, output=2),
            cost_usd=cost_usd,
            output_digest=combine_output_digests([ZERO_DIGEST, ONE_DIGEST]),
            sample_count=2,
            passed_samples=1,
            samples=samples,
        )
    return BaselineCase(
        status=status,
        latency_ms=latency_ms,
        tokens=BaselineTokens(input=10, output=2),
        cost_usd=cost_usd,
        output_digest=ZERO_DIGEST,
    )


def synthetic_case_result(
    *,
    endpoint: str = "candidate",
    case_id: str = "multi",
    samples: tuple[SampleResult, ...] | None = None,
) -> CaseResult:
    if samples is None:
        execution = ExecutionResult(
            case_id,
            endpoint,
            1,
            100.0,
            Completion("synthetic raw reply", 10, 2),
            None,
        )
        sample = SampleResult(0, execution, "pass", assertion=AssertionResult(True))
        samples = (sample,)
    return CaseResult(samples[0].execution, "pass", sample_results=samples)


def test_controller_runs_gate_and_renders_rows_details_and_reports(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config_path = write_gate(tmp_path / "gate.yaml")
    install_http(monkeypatch, {"basic": "OK", "multi": "OK-FINE"})
    controller = GuiController(config_path)

    run = controller.run()

    assert run.baseline_available is False
    assert run.baseline_target == tmp_path / "gate.baseline.json"
    assert run.gate.exit_code == 0
    assert run.gate.issues == []
    assert [result.execution.case_id for result in run.results] == ["basic", "multi"]
    assert controller.settings is run.settings
    assert controller.results == run.results
    assert controller.gate is run.gate

    rows = build_case_rows(run.results, run.settings)
    assert [row.status_label for row in rows] == ["通过", "通过"]
    assert rows[0].description == "基础用例"
    assert rows[1].tags == ("detail",)
    assert rows[1].weight == 2
    assert rows[1].samples == "1/1"
    assert rows[1].cost_usd == pytest.approx(0.00001)

    detail = build_case_detail(run.results[1], run.gate, cost_usd=rows[1].cost_usd)
    assert detail.title == "multi · 通过"
    assert "状态 通过" in detail.summary
    assert "费用 $0.00001" in detail.summary
    assert [item.label for item in detail.assertions] == ["断言 1", "断言 2"]
    assert [item.type for item in detail.assertions] == ["contains", "not_regex"]
    assert [item.status_label for item in detail.assertions] == ["通过", "通过"]
    assert detail.baseline_text == "本次运行没有可用的基线，无法进行基线对比。"

    markdown = controller.render_report(OutputFormat.MARKDOWN)
    json_report = json.loads(controller.render_report(OutputFormat.JSON))
    junit = fromstring(controller.render_report(OutputFormat.JUNIT))
    assert "## promptbarrier 评测报告" in markdown
    assert json_report["gate"]["exit_code"] == 0
    assert junit.tag == "testsuite"
    assert "OK-FINE" not in markdown
    assert "OK-FINE" not in json.dumps(json_report)
    assert "OK-FINE" not in controller.render_report(OutputFormat.JUNIT)


def test_controller_filters_by_tag_and_reports_baseline_changes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config_path = write_gate(tmp_path / "gate.yaml")
    install_http(monkeypatch, {"basic": "OK", "multi": "OK-FINE"})
    controller = GuiController(config_path)
    initial = controller.update_baseline("建立初始基线")
    assert initial.written

    install_http(monkeypatch, {"basic": "WRONG", "multi": "OK-BAD"})
    filtered = controller.run(tag="detail")

    assert len(filtered.results) == 1
    assert filtered.results[0].execution.case_id == "multi"
    assert filtered.gate.exit_code == 1
    detail = build_case_detail(filtered.results[0], filtered.gate)
    assert "基线：通过" in detail.baseline_text
    assert "当前：失败" in detail.baseline_text
    assert "回复指纹：已变化" in detail.baseline_text
    assert "延迟差：" in detail.baseline_text
    assert "费用差：" in detail.baseline_text
    assert "OK-BAD" not in detail.baseline_text

    with pytest.raises(ConfigError, match="未配置端点"):
        controller.run(endpoint_name="missing")
    with pytest.raises(ConfigError, match="未匹配任何用例"):
        controller.run(tag="missing")


def test_api_key_statuses_and_summary_never_expose_secret(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config_path = tmp_path / "gate.yaml"
    document: dict[str, Any] = {
        "version": 1,
        "endpoints": [
            endpoint_document("candidate", api_key_env="PROMPTBARRIER_GUI_TEST_KEY"),
            endpoint_document("open"),
        ],
        "cases": default_cases(),
    }
    config_path.write_text(yaml.safe_dump(document, allow_unicode=True), encoding="utf-8")
    config = load_config(config_path)

    monkeypatch.setenv("PROMPTBARRIER_GUI_TEST_KEY", "super-secret-value")
    statuses = api_key_statuses(config)
    assert statuses == [
        ApiKeyStatus(
            endpoint="candidate",
            variable="PROMPTBARRIER_GUI_TEST_KEY",
            configured=True,
        )
    ]
    summary = format_api_key_summary(statuses)
    assert "已设置 PROMPTBARRIER_GUI_TEST_KEY" in summary
    assert "super-secret-value" not in summary

    monkeypatch.setenv("PROMPTBARRIER_GUI_TEST_KEY", "   ")
    assert not api_key_statuses(config)[0].configured
    assert "未设置" in format_api_key_summary(api_key_statuses(config))
    assert format_api_key_summary([]) == "无需 API 密钥"

    monkeypatch.setenv("PROMPTBARRIER_GUI_TEST_KEY", "super-secret-value")
    assert "super-secret-value" not in format_api_key_summary(api_key_statuses(config))


def test_update_baseline_success_and_blank_reason_rejected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config_path = write_gate(tmp_path / "gate.yaml")
    calls = install_http(monkeypatch, {"basic": "OK", "multi": "OK-FINE"})
    controller = GuiController(config_path)

    with pytest.raises(ConfigError, match="非空原因"):
        controller.update_baseline(" \t\n")
    assert calls == []
    assert controller.baseline_target_path() == tmp_path / "gate.baseline.json"

    outcome = controller.update_baseline(" 调整提示词 ")
    assert outcome.written is True
    assert outcome.reason == "调整提示词"
    assert outcome.exit_code == 0
    assert outcome.target == tmp_path / "gate.baseline.json"
    assert outcome.baseline is not None
    assert outcome.baseline.reason == "调整提示词"
    baseline = load_baseline(outcome.target)
    assert baseline is not None and baseline.reason == "调整提示词"

    rerun = controller.run()
    assert rerun.gate.exit_code == 0
    assert rerun.gate.issues == []
    assert rerun.gate.comparison is not None


def test_update_baseline_refuses_to_write_on_execution_errors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config_path = write_gate(tmp_path / "gate.yaml")
    install_http(monkeypatch, {"basic": "OK", "multi": "OK-FINE"})
    controller = GuiController(config_path)
    initial = controller.update_baseline("初始基线")
    assert initial.written
    baseline_path = initial.target
    original = baseline_path.read_bytes()

    missing_env = "PROMPTBARRIER_GUI_MISSING_KEY"
    monkeypatch.delenv(missing_env, raising=False)
    write_gate(config_path, api_key_env=missing_env)
    config_error = controller.update_baseline("不应写入")
    assert config_error.written is False
    assert config_error.exit_code == 2
    assert config_error.baseline is None
    assert config_error.gate.exit_code == 2
    assert baseline_path.read_bytes() == original

    write_gate(config_path)
    install_http(monkeypatch, {}, status=403)
    http_error = controller.update_baseline("不应写入")
    assert http_error.written is False
    assert http_error.exit_code == 3
    assert http_error.baseline is None
    assert http_error.gate.exit_code == 3
    assert baseline_path.read_bytes() == original


def test_render_report_requires_a_completed_run(tmp_path: Path) -> None:
    controller = GuiController(write_gate(tmp_path / "gate.yaml"))
    with pytest.raises(ConfigError, match="请先运行评测"):
        controller.render_report(OutputFormat.JSON)


def test_case_cost_and_rows_cover_unknown_values_and_missing_metadata(tmp_path: Path) -> None:
    config = load_config(write_gate(tmp_path / "gate.yaml", price=None))
    endpoint = config.endpoints[0].model_copy(
        update={"price_per_1k_input": 0.001, "price_per_1k_output": 0.002}
    )
    first_execution = ExecutionResult(
        "multi", "candidate", 1, 90.0, Completion("raw", 10, 2), None, sample=0
    )
    second_execution = ExecutionResult(
        "multi", "candidate", 1, 110.0, Completion("raw", 20, 4), None, sample=1
    )
    samples = (
        SampleResult(0, first_execution, "pass", assertion=AssertionResult(True)),
        SampleResult(1, second_execution, "pass", assertion=AssertionResult(True)),
    )
    result = CaseResult(first_execution, "pass", sample_results=samples)
    assert case_cost_usd(result, endpoint) == pytest.approx(0.000042)
    assert case_cost_usd(result, None) is None
    assert case_cost_usd(result, endpoint.model_copy(update={"price_per_1k_input": None})) is None

    unknown_tokens_execution = ExecutionResult(
        "basic", "candidate", 1, 50.0, Completion("raw", None, 2), None
    )
    unknown_tokens = CaseResult(
        unknown_tokens_execution,
        "pass",
        assertion=AssertionResult(True),
    )
    assert case_cost_usd(unknown_tokens, endpoint) is None

    huge_price = endpoint.model_copy(update={"price_per_1k_input": 1e308})
    assert case_cost_usd(unknown_tokens, huge_price) is None
    overflowing_execution = ExecutionResult(
        "multi", "candidate", 1, 90.0, Completion("raw", 10_000, 0), None
    )
    overflowing_result = CaseResult(
        overflowing_execution,
        "pass",
        assertion=AssertionResult(True),
    )
    assert case_cost_usd(overflowing_result, huge_price) is None

    transport_error = ExecutionError("transport", "connection failed\nretry")
    unknown_case = CaseResult(
        ExecutionResult(
            "missing-case",
            "missing-endpoint",
            1,
            25.0,
            Completion("raw"),
            transport_error,
        ),
        "pass",
        error=transport_error,
    )
    rows = build_case_rows([unknown_case], config)
    assert rows[0].description == ""
    assert rows[0].tags == ()
    assert rows[0].weight == 1
    assert rows[0].status_label == "错误"
    assert rows[0].cost_usd is None
    assert rows[0].reason == "connection failed retry"


def test_case_detail_covers_multi_sample_and_execution_error() -> None:
    first_execution = ExecutionResult(
        "multi", "candidate", 1, 90.0, Completion("raw", 10, 2), None, sample=0
    )
    second_execution = ExecutionResult(
        "multi", "candidate", 1, 110.0, Completion("raw", 10, 2), None, sample=1
    )
    first = SampleResult(
        0,
        first_execution,
        "pass",
        assertion=AssertionResult(True),
        assertion_results=(
            AssertionOutcome(0, "exact", True),
            AssertionOutcome(1, "llm_judge", True, score=0.9),
        ),
    )
    second = SampleResult(
        1,
        second_execution,
        "pass",
        assertion=AssertionResult(False, "low score"),
        assertion_results=(
            AssertionOutcome(0, "exact", True),
            AssertionOutcome(1, "llm_judge", False, reason="low score\nline", score=0.5),
        ),
    )
    result = CaseResult(first_execution, "pass", sample_results=(first, second))

    detail = build_case_detail(result, None)

    assert detail.title == "multi · 不稳定"
    assert [item.label for item in detail.assertions] == [
        "样本 1 · 断言 1",
        "样本 1 · 断言 2",
        "样本 2 · 断言 1",
        "样本 2 · 断言 2",
    ]
    assert detail.assertions[1].score_text == "0.9"
    assert detail.assertions[3].score_text == "0.5"
    assert detail.assertions[3].reason == "low score line"
    assert detail.baseline_text == "尚未运行门禁，无法比较基线。"

    error = ExecutionError("http", "HTTP 500")
    error_execution = ExecutionResult("multi", "candidate", 1, 100.0, None, error)
    error_sample = SampleResult(0, error_execution, "pass", error=error)
    error_result = CaseResult(error_execution, "pass", sample_results=(error_sample,))
    error_detail = build_case_detail(error_result, GateResult(exit_code=3))
    assert len(error_detail.assertions) == 1
    assertion = error_detail.assertions[0]
    assert (assertion.label, assertion.type, assertion.status_label) == (
        "执行",
        "执行",
        "错误",
    )
    assert assertion.reason == "HTTP 500"
    assert error_detail.baseline_text == "本次运行没有可用的基线，无法进行基线对比。"


def test_baseline_comparison_text_covers_added_removed_unchanged_and_missing() -> None:
    result = synthetic_case_result()
    endpoint_diff_base = EndpointDiff(
        change="changed",
        baseline=None,
        current=EndpointMetrics(pass_rate=1.0, p95_latency_ms=100, total_cost_usd=0.001),
        pass_rate_delta=None,
        p95_latency_delta_ms=None,
        total_cost_delta_usd=None,
        total_cost_increase_pct=None,
        cases={},
    )

    added_case = CaseDiff(
        change="added",
        baseline=None,
        current=baseline_case(multi=True),
        latency_delta_ms=None,
        cost_delta_usd=None,
        output_changed=None,
    )
    added_gate = GateResult(
        exit_code=0,
        comparison=BaselineDiff(
            cases_digest_changed=True,
            endpoints={
                "candidate": endpoint_diff_base.model_copy(update={"cases": {"multi": added_case}})
            },
        ),
    )
    added_text = baseline_comparison_text(result, added_gate)
    assert "基线状态：新增" in added_text
    assert "基线：无记录" in added_text
    assert "当前：不稳定 · 样本 1/2" in added_text
    assert "回复指纹" not in added_text
    assert "用例指纹已变化" in added_text

    removed_case = CaseDiff(
        change="removed",
        baseline=baseline_case("fail"),
        current=None,
        latency_delta_ms=None,
        cost_delta_usd=None,
        output_changed=None,
    )
    removed_gate = GateResult(
        exit_code=0,
        comparison=BaselineDiff(
            cases_digest_changed=False,
            endpoints={
                "candidate": endpoint_diff_base.model_copy(
                    update={"cases": {"multi": removed_case}}
                )
            },
        ),
    )
    removed_text = baseline_comparison_text(result, removed_gate)
    assert "基线状态：移除" in removed_text
    assert "基线：失败 · 样本 0/1" in removed_text
    assert "当前：无记录" in removed_text

    unchanged_case = CaseDiff(
        change="unchanged",
        baseline=baseline_case(),
        current=baseline_case(),
        latency_delta_ms=0,
        cost_delta_usd=0,
        output_changed=False,
    )
    unchanged_gate = GateResult(
        exit_code=0,
        comparison=BaselineDiff(
            cases_digest_changed=False,
            endpoints={
                "candidate": endpoint_diff_base.model_copy(
                    update={"cases": {"multi": unchanged_case}}
                )
            },
        ),
    )
    unchanged_text = baseline_comparison_text(result, unchanged_gate)
    assert "基线状态：未变化" in unchanged_text
    assert "回复指纹：未变化" in unchanged_text
    assert "延迟差：+0 ms" in unchanged_text
    assert "费用差：+$0" in unchanged_text

    assert (
        baseline_comparison_text(
            result,
            GateResult(
                exit_code=0,
                comparison=BaselineDiff(cases_digest_changed=False, endpoints={}),
            ),
        )
        == "基线中未找到该端点记录。"
    )
    assert (
        baseline_comparison_text(
            result,
            GateResult(
                exit_code=0,
                comparison=BaselineDiff(
                    cases_digest_changed=False,
                    endpoints={"candidate": endpoint_diff_base},
                ),
            ),
        )
        == "基线中未找到该用例记录。"
    )


def test_build_gate_issues_formats_locations_and_levels() -> None:
    assert build_gate_issues(None) == []
    gate = GateResult(
        exit_code=1,
        issues=[
            GateIssue(
                rule="min_pass_rate",
                level="fail",
                message="低于\n下限",
                endpoint="candidate",
            ),
            GateIssue(
                rule="max_case_cost_usd",
                level="warn",
                message="费用超限",
                endpoint="candidate",
                case_id="multi",
            ),
            GateIssue.model_construct(
                rule="custom",
                level="info",
                message="提示",
            ),
        ],
    )
    rows = build_gate_issues(gate)
    assert [(row.level_label, row.rule, row.location, row.message) for row in rows] == [
        ("阻断", "min_pass_rate", "candidate", "低于 下限"),
        ("告警", "max_case_cost_usd", "candidate / multi", "费用超限"),
        ("信息", "custom", "—", "提示"),
    ]
