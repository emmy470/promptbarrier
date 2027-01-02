"""Headless controller and display helpers for the desktop application."""

from __future__ import annotations

import asyncio
import os
from collections.abc import Sequence
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path

from httpx import AsyncClient

from promptbarrier.baseline.diff import GateResult, evaluate_gate
from promptbarrier.baseline.store import (
    baseline_path,
    build_baseline,
    load_baseline,
    write_baseline,
)
from promptbarrier.config import ConfigError, load_config
from promptbarrier.gui_dashboard import (
    STATUS_LABELS,
    STATUS_LABELS_EN,
    format_cost,
    format_latency,
    format_latency_delta,
)
from promptbarrier.models import Baseline, BaselineCase, Endpoint, GateConfig
from promptbarrier.report import OutputFormat, render_results
from promptbarrier.report.common import single_line
from promptbarrier.runner.evaluation import (
    CaseResult,
    evaluate,
    evaluation_error_code,
)

ASSERTION_STATUS_LABELS = {
    "pass": "通过",
    "fail": "失败",
    "error": "错误",
}
ASSERTION_STATUS_LABELS_EN = {
    "pass": "Pass",
    "fail": "Fail",
    "error": "Error",
}
ISSUE_LEVEL_LABELS = {
    "fail": "阻断",
    "warn": "告警",
    "info": "信息",
}
ISSUE_LEVEL_LABELS_EN = {
    "fail": "Block",
    "warn": "Warn",
    "info": "Info",
}
CASE_CHANGE_LABELS = {
    "added": "新增",
    "removed": "移除",
    "changed": "变化",
    "unchanged": "未变化",
}
CASE_CHANGE_LABELS_EN = {
    "added": "added",
    "removed": "removed",
    "changed": "changed",
    "unchanged": "unchanged",
}


def _status_label(language: str, status: str) -> str:
    return (STATUS_LABELS_EN if language == "en" else STATUS_LABELS).get(status, status)


def _assertion_status_label(language: str, status: str) -> str:
    return (ASSERTION_STATUS_LABELS_EN if language == "en" else ASSERTION_STATUS_LABELS).get(
        status, _status_label(language, status)
    )


def _issue_level_label(language: str, level: str) -> str:
    return (ISSUE_LEVEL_LABELS_EN if language == "en" else ISSUE_LEVEL_LABELS).get(level, level)


@dataclass(frozen=True)
class ApiKeyStatus:
    """Whether the environment variable required by an endpoint is populated."""

    endpoint: str
    variable: str
    configured: bool


@dataclass(frozen=True)
class GuiRun:
    """State produced by one evaluation run."""

    settings: GateConfig
    results: tuple[CaseResult, ...]
    gate: GateResult
    baseline_target: Path
    baseline_available: bool


@dataclass(frozen=True)
class BaselineUpdateOutcome:
    """State produced by an attempt to write a full-run baseline."""

    written: bool
    settings: GateConfig
    results: tuple[CaseResult, ...]
    gate: GateResult
    target: Path
    exit_code: int
    reason: str
    baseline: Baseline | None = None


@dataclass(frozen=True)
class CaseRow:
    """One row in the case results table."""

    endpoint: str
    case_id: str
    description: str
    tags: tuple[str, ...]
    weight: int
    status: str
    status_label: str
    samples: str
    passed_samples: int
    total_samples: int
    latency_ms: float
    cost_usd: float | None
    reason: str


@dataclass(frozen=True)
class AssertionDetailRow:
    """One assertion or execution failure shown for a selected case."""

    label: str
    type: str
    status: str
    status_label: str
    score_text: str
    reason: str


@dataclass(frozen=True)
class CaseDetail:
    """Assertion details and baseline comparison for one case."""

    title: str
    summary: str
    assertions: tuple[AssertionDetailRow, ...]
    baseline_text: str


@dataclass(frozen=True)
class GateIssueRow:
    """One gate diagnostic row."""

    level: str
    level_label: str
    rule: str
    location: str
    message: str
    endpoint: str | None = None
    case_id: str | None = None


@dataclass
class GuiController:
    """Evaluation and baseline workflow shared by the Tk view and tests."""

    config_path: Path
    settings: GateConfig | None = None
    results: tuple[CaseResult, ...] = ()
    gate: GateResult | None = None
    baseline: Baseline | None = None
    baseline_target: Path | None = None

    def __post_init__(self) -> None:
        self.config_path = Path(self.config_path)

    def baseline_target_path(self) -> Path:
        """Resolve the baseline path from the current configuration."""

        settings = load_config(self.config_path)
        return baseline_path(self.config_path, settings)

    def run(self, *, endpoint_name: str | None = None, tag: str | None = None) -> GuiRun:
        """Evaluate the configured scope and apply the gate against the baseline."""

        settings = load_config(self.config_path)
        target = baseline_path(self.config_path, settings)
        baseline = load_baseline(target)
        results = tuple(asyncio.run(_evaluate_run(settings, endpoint_name=endpoint_name, tag=tag)))
        gate = evaluate_gate(settings, results, baseline, endpoint_name=endpoint_name, tag=tag)
        self.settings = settings
        self.results = results
        self.gate = gate
        self.baseline = baseline
        self.baseline_target = target
        return GuiRun(
            settings=settings,
            results=results,
            gate=gate,
            baseline_target=target,
            baseline_available=baseline is not None,
        )

    def update_baseline(self, reason: str) -> BaselineUpdateOutcome:
        """Run all endpoints and cases, then replace the baseline when evaluation succeeds."""

        cleaned = reason.strip()
        if not cleaned:
            raise ConfigError("更新基线须填写非空原因")
        settings = load_config(self.config_path)
        target = baseline_path(self.config_path, settings)
        existing = load_baseline(target)
        results = tuple(asyncio.run(_evaluate_run(settings)))
        error_code = evaluation_error_code(results)
        if error_code is not None:
            gate = evaluate_gate(settings, results, existing)
            self.settings = settings
            self.results = results
            self.gate = gate
            self.baseline = existing
            self.baseline_target = target
            return BaselineUpdateOutcome(
                written=False,
                settings=settings,
                results=results,
                gate=gate,
                target=target,
                exit_code=error_code,
                reason=cleaned,
            )

        baseline = build_baseline(settings, results, reason=cleaned)
        write_baseline(target, baseline)
        gate = evaluate_gate(settings, results, baseline)
        self.settings = settings
        self.results = results
        self.gate = gate
        self.baseline = baseline
        self.baseline_target = target
        return BaselineUpdateOutcome(
            written=True,
            settings=settings,
            results=results,
            gate=gate,
            target=target,
            exit_code=gate.exit_code,
            reason=cleaned,
            baseline=baseline,
        )

    def render_report(self, output_format: OutputFormat) -> str:
        """Render the most recent run in the requested report format."""

        if self.gate is None or not self.results:
            raise ConfigError("请先运行评测")
        return render_results(self.results, output_format, gate=self.gate)


async def _evaluate_run(
    config: GateConfig,
    *,
    endpoint_name: str | None = None,
    tag: str | None = None,
) -> list[CaseResult]:
    async with AsyncClient() as client:
        return await evaluate(client, config, endpoint_name=endpoint_name, tag=tag)


def api_key_statuses(config: GateConfig) -> list[ApiKeyStatus]:
    """Report required environment variables without exposing their values."""

    statuses: list[ApiKeyStatus] = []
    for endpoint in config.endpoints:
        variable = endpoint.api_key_env
        if variable is None:
            continue
        statuses.append(
            ApiKeyStatus(
                endpoint=endpoint.name,
                variable=variable,
                configured=bool(os.environ.get(variable, "").strip()),
            )
        )
    return statuses


def format_api_key_summary(statuses: Sequence[ApiKeyStatus], *, language: str = "zh") -> str:
    """Build a compact readiness line that never contains key values."""

    if not statuses:
        return "No API key required" if language == "en" else "无需 API 密钥"
    if language == "en":
        parts = [
            f"{item.endpoint}: {'set' if item.configured else 'not set'} {item.variable}"
            for item in statuses
        ]
        return "API keys · " + "; ".join(parts)
    parts = [
        f"{item.endpoint}：{'已设置' if item.configured else '未设置'} {item.variable}"
        for item in statuses
    ]
    return "密钥环境 · " + "；".join(parts)


def case_cost_usd(result: CaseResult, endpoint: Endpoint | None) -> float | None:
    """Estimate one case cost from all samples, matching baseline rounding."""

    if endpoint is None:
        return None
    input_price = endpoint.price_per_1k_input
    output_price = endpoint.price_per_1k_output
    if input_price is None or output_price is None:
        return None
    input_tokens = 0
    output_tokens = 0
    for sample in result.samples:
        completion = sample.execution.completion
        if (
            completion is None
            or completion.input_tokens is None
            or completion.output_tokens is None
        ):
            return None
        input_tokens += completion.input_tokens
        output_tokens += completion.output_tokens
    cost = (
        input_tokens * Fraction(str(input_price)) + output_tokens * Fraction(str(output_price))
    ) / 1000
    microdollars = int(cost * 1_000_000 + Fraction(1, 2))
    try:
        return microdollars / 1_000_000
    except OverflowError:
        return None


def build_case_rows(
    results: Sequence[CaseResult],
    config: GateConfig,
    *,
    language: str = "zh",
) -> list[CaseRow]:
    """Convert evaluation results into rows for the case table."""

    endpoints = {endpoint.name: endpoint for endpoint in config.endpoints}
    cases = {case.id: case for case in config.cases}
    rows: list[CaseRow] = []
    for result in results:
        case = cases.get(result.execution.case_id)
        endpoint = endpoints.get(result.execution.endpoint_name)
        status = result.status
        rows.append(
            CaseRow(
                endpoint=result.execution.endpoint_name,
                case_id=result.execution.case_id,
                description=single_line(case.description)
                if case is not None and case.description
                else "",
                tags=tuple(case.tags) if case is not None else (),
                weight=case.weight if case is not None else 1,
                status=status,
                status_label=_status_label(language, status),
                samples=f"{result.passed_samples}/{result.total_samples}",
                passed_samples=result.passed_samples,
                total_samples=result.total_samples,
                latency_ms=result.latency_ms,
                cost_usd=case_cost_usd(result, endpoint),
                reason=single_line(result.reason) if result.reason else "",
            )
        )
    return rows


def build_case_detail(
    result: CaseResult,
    gate: GateResult | None,
    *,
    cost_usd: float | None = None,
    language: str = "zh",
) -> CaseDetail:
    """Build assertion and baseline detail without exposing raw model replies."""

    zh = language != "en"
    status = result.status
    status_label = _status_label(language, status)
    if zh:
        summary = (
            f"端点 {result.execution.endpoint_name} · 状态 {status_label} · "
            f"样本 {result.passed_samples}/{result.total_samples} · "
            f"延迟 {format_latency(result.latency_ms)}"
        )
        if cost_usd is not None:
            summary += f" · 费用 {format_cost(cost_usd)}"
    else:
        summary = (
            f"Endpoint {result.execution.endpoint_name} · status {status_label} · "
            f"samples {result.passed_samples}/{result.total_samples} · "
            f"latency {format_latency(result.latency_ms)}"
        )
        if cost_usd is not None:
            summary += f" · cost {format_cost(cost_usd)}"

    assertion_rows: list[AssertionDetailRow] = []
    samples = result.samples
    multi_sample = len(samples) > 1
    for sample_index, sample in enumerate(samples, start=1):
        if sample.assertion_results:
            for outcome in sample.assertion_results:
                if zh:
                    label = (
                        f"样本 {sample_index} · 断言 {outcome.number}"
                        if multi_sample
                        else f"断言 {outcome.number}"
                    )
                else:
                    label = (
                        f"Sample {sample_index} · assertion {outcome.number}"
                        if multi_sample
                        else f"Assertion {outcome.number}"
                    )
                assertion_rows.append(
                    AssertionDetailRow(
                        label=label,
                        type=outcome.type,
                        status=outcome.status,
                        status_label=_assertion_status_label(language, outcome.status),
                        score_text="—" if outcome.score is None else f"{outcome.score:g}",
                        reason=single_line(outcome.reason) if outcome.reason else "",
                    )
                )
            continue

        sample_status = sample.status
        sample_label = (
            (f"样本 {sample_index}" if multi_sample else "执行")
            if zh
            else (f"Sample {sample_index}" if multi_sample else "Execution")
        )
        reason = sample.reason
        if reason is None and sample.error is not None:
            reason = sample.error.message
        assertion_rows.append(
            AssertionDetailRow(
                label=sample_label,
                type="执行" if zh else "Execution",
                status=sample_status,
                status_label=_assertion_status_label(language, sample_status),
                score_text="—",
                reason=single_line(reason)
                if reason
                else ("未执行断言" if zh else "No assertion ran"),
            )
        )

    return CaseDetail(
        title=f"{result.execution.case_id} · {status_label}",
        summary=summary,
        assertions=tuple(assertion_rows),
        baseline_text=baseline_comparison_text(result, gate, language=language),
    )


def baseline_comparison_text(
    result: CaseResult,
    gate: GateResult | None,
    *,
    language: str = "zh",
) -> str:
    """Describe status, latency, cost, and output-digest changes for one case."""

    zh = language != "en"
    if gate is None:
        return "尚未运行门禁，无法比较基线。" if zh else "Gate has not run; no baseline comparison."
    comparison = gate.comparison
    if comparison is None:
        return (
            "本次运行没有可用的基线，无法进行基线对比。"
            if zh
            else "No baseline is available for this run."
        )
    endpoint_diff = comparison.endpoints.get(result.execution.endpoint_name)
    if endpoint_diff is None:
        return "基线中未找到该端点记录。" if zh else "Endpoint not found in the baseline."
    case_diff = endpoint_diff.cases.get(result.execution.case_id)
    if case_diff is None:
        return "基线中未找到该用例记录。" if zh else "Case not found in the baseline."

    change_label = (
        CASE_CHANGE_LABELS.get(case_diff.change, case_diff.change)
        if zh
        else CASE_CHANGE_LABELS_EN.get(case_diff.change, case_diff.change)
    )
    lines = [f"基线状态：{change_label}" if zh else f"Baseline status: {change_label}"]
    lines.append(_baseline_record_line("基线" if zh else "Baseline", case_diff.baseline, language))
    lines.append(_baseline_record_line("当前" if zh else "Current", case_diff.current, language))
    if case_diff.output_changed is not None:
        if zh:
            lines.append(f"回复指纹：{'已变化' if case_diff.output_changed else '未变化'}")
        else:
            lines.append(f"Output digest: {'changed' if case_diff.output_changed else 'unchanged'}")
    if case_diff.latency_delta_ms is not None:
        lines.append(
            f"延迟差：{format_latency_delta(case_diff.latency_delta_ms)}"
            if zh
            else f"Latency delta: {format_latency_delta(case_diff.latency_delta_ms)}"
        )
    if case_diff.cost_delta_usd is not None:
        lines.append(
            f"费用差：{format_cost(case_diff.cost_delta_usd, signed=True)}"
            if zh
            else f"Cost delta: {format_cost(case_diff.cost_delta_usd, signed=True)}"
        )
    if comparison.cases_digest_changed:
        lines.append(
            "用例指纹已变化，可通过更新基线接受新定义。"
            if zh
            else "Case digest changed; update the baseline to accept the new definition."
        )
    return "\n".join(lines)


def _baseline_record_line(label: str, record: BaselineCase | None, language: str = "zh") -> str:
    if record is None:
        return f"{label}：无记录" if language != "en" else f"{label}: no record"
    status = _status_label(language, record.status)
    if language == "en":
        return (
            f"{label}: {status} · samples {_baseline_sample_text(record)} · "
            f"latency {format_latency(record.latency_ms)} · cost {format_cost(record.cost_usd)}"
        )
    return (
        f"{label}：{status} · "
        f"样本 {_baseline_sample_text(record)} · "
        f"延迟 {format_latency(record.latency_ms)} · 费用 {format_cost(record.cost_usd)}"
    )


def _baseline_sample_text(record: BaselineCase) -> str:
    if record.sample_count is not None and record.passed_samples is not None:
        return f"{record.passed_samples}/{record.sample_count}"
    return "1/1" if record.status == "pass" else "0/1"


def build_gate_issues(gate: GateResult | None, *, language: str = "zh") -> list[GateIssueRow]:
    """Convert gate issues into rows for the diagnostics table."""

    if gate is None:
        return []
    rows: list[GateIssueRow] = []
    for issue in gate.issues:
        location_parts = [part for part in (issue.endpoint, issue.case_id) if part is not None]
        rows.append(
            GateIssueRow(
                level=issue.level,
                level_label=_issue_level_label(language, issue.level),
                rule=issue.rule,
                location=" / ".join(location_parts) if location_parts else "—",
                message=single_line(issue.message),
                endpoint=issue.endpoint,
                case_id=issue.case_id,
            )
        )
    return rows
