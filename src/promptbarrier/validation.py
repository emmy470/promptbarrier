"""Offline configuration preflight shared by the CLI and desktop UI."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Literal

from promptbarrier.baseline.store import (
    BaselineError,
    baseline_path,
    cases_digest,
    load_baseline,
)
from promptbarrier.config import ConfigError, load_config

DiagnosticLevel = Literal["error", "warning"]
EnvironmentState = Literal["configured", "missing", "invalid"]
BaselineState = Literal["valid", "missing", "invalid", "unchecked"]


class ValidationFormat(StrEnum):
    TEXT = "text"
    JSON = "json"


@dataclass(frozen=True)
class ValidationDiagnostic:
    """One actionable validation error or warning."""

    level: DiagnosticLevel
    rule: str
    location: str
    message: str


@dataclass(frozen=True)
class EnvironmentCheck:
    """Whether an endpoint credential variable is populated without exposing its value."""

    endpoint: str
    variable: str
    status: EnvironmentState


@dataclass(frozen=True)
class ValidationReport:
    """Structured result of an offline configuration check."""

    config_path: Path
    config_loaded: bool
    endpoints: int
    cases: int
    environment: tuple[EnvironmentCheck, ...]
    baseline_path: Path | None
    baseline_status: BaselineState
    diagnostics: tuple[ValidationDiagnostic, ...]

    @property
    def errors(self) -> tuple[ValidationDiagnostic, ...]:
        return tuple(item for item in self.diagnostics if item.level == "error")

    @property
    def warnings(self) -> tuple[ValidationDiagnostic, ...]:
        return tuple(item for item in self.diagnostics if item.level == "warning")

    @property
    def exit_code(self) -> Literal[0, 2]:
        return 2 if self.errors else 0


def environment_state(variable: str) -> EnvironmentState:
    """Match provider Bearer-token checks without returning or logging the value."""
    value = os.environ.get(variable, "").strip()
    if not value:
        return "missing"
    if not all("!" <= character <= "~" for character in value):
        return "invalid"
    return "configured"


def validate_config(
    path: str | Path = "gate.yaml",
    *,
    require_baseline: bool = False,
) -> ValidationReport:
    """Check configuration, references, credentials, baseline, and pricing offline."""
    source = Path(path)
    try:
        config = load_config(source)
    except ConfigError as exc:
        load_diagnostics = tuple(
            ValidationDiagnostic("error", "config", location, message)
            for location, message in _error_details(exc, source)
        )
        return ValidationReport(
            config_path=source,
            config_loaded=False,
            endpoints=0,
            cases=0,
            environment=(),
            baseline_path=None,
            baseline_status="unchecked",
            diagnostics=load_diagnostics,
        )

    environment: list[EnvironmentCheck] = []
    diagnostics: list[ValidationDiagnostic] = []
    for index, endpoint in enumerate(config.endpoints):
        variable = endpoint.api_key_env
        if variable is None:
            continue
        status = environment_state(variable)
        environment.append(
            EnvironmentCheck(endpoint=endpoint.name, variable=variable, status=status)
        )
        if status == "missing":
            diagnostics.append(
                ValidationDiagnostic(
                    level="error",
                    rule="env_missing",
                    location=f"endpoints[{index}].api_key_env",
                    message=f"端点 {endpoint.name} 所需的环境变量 {variable} 未设置或为空",
                )
            )
        elif status == "invalid":
            diagnostics.append(
                ValidationDiagnostic(
                    level="error",
                    rule="env_invalid",
                    location=f"endpoints[{index}].api_key_env",
                    message=f"端点 {endpoint.name} 的环境变量 {variable} 不是有效的 Bearer 凭据",
                )
            )

    target = baseline_path(source, config)
    baseline_status: BaselineState
    try:
        baseline = load_baseline(target)
    except BaselineError as exc:
        baseline_status = "invalid"
        diagnostics.extend(
            ValidationDiagnostic("error", "baseline_invalid", location, message)
            for location, message in _error_details(exc, target)
        )
    else:
        if baseline is None:
            baseline_status = "missing"
            if require_baseline:
                diagnostics.append(
                    ValidationDiagnostic(
                        level="error",
                        rule="baseline_missing",
                        location="baseline",
                        message=(f"缺少基线文件 {target}，--require-baseline 要求先建立基线"),
                    )
                )
            else:
                diagnostics.append(
                    ValidationDiagnostic(
                        level="warning",
                        rule="baseline_missing",
                        location="baseline",
                        message=f"尚未建立基线 {target}，运行门禁时将只检查绝对阈值",
                    )
                )
        else:
            baseline_status = "valid"
            if baseline.cases_digest != cases_digest(config.cases):
                diagnostics.append(
                    ValidationDiagnostic(
                        level="warning",
                        rule="baseline_digest_changed",
                        location=str(target),
                        message="基线用例指纹与当前配置不一致，请通过 baseline update 更新基线",
                    )
                )

    cost_gate_enabled = (
        config.thresholds.max_case_cost_usd is not None
        or config.thresholds.max_total_cost_increase_pct is not None
    )
    if cost_gate_enabled:
        for index, endpoint in enumerate(config.endpoints):
            missing_fields = [
                field
                for field, value in (
                    ("price_per_1k_input", endpoint.price_per_1k_input),
                    ("price_per_1k_output", endpoint.price_per_1k_output),
                )
                if value is None
            ]
            if missing_fields:
                diagnostics.append(
                    ValidationDiagnostic(
                        level="warning",
                        rule="pricing_missing",
                        location=f"endpoints[{index}].{missing_fields[0]}",
                        message=(
                            f"已启用费用门槛，但端点 {endpoint.name} 缺少"
                            f" {'、'.join(missing_fields)}，无法完整估算费用"
                        ),
                    )
                )

    return ValidationReport(
        config_path=source,
        config_loaded=True,
        endpoints=len(config.endpoints),
        cases=len(config.cases),
        environment=tuple(environment),
        baseline_path=target,
        baseline_status=baseline_status,
        diagnostics=tuple(diagnostics),
    )


def render_validation_text(report: ValidationReport) -> str:
    """Render validation findings without exposing credential values."""
    errors = len(report.errors)
    warnings = len(report.warnings)
    lines: list[str] = []
    if not report.config_loaded:
        lines.append(f"配置检查未通过：{errors} 个错误。")
    elif errors:
        summary = f"配置检查未通过：{errors} 个错误"
        if warnings:
            summary += f"，{warnings} 个告警"
        lines.append(summary + "。")
    elif warnings:
        lines.append(
            f"配置有效：{report.endpoints} 个端点，{report.cases} 条用例，{warnings} 个告警。"
        )
    else:
        lines.append(f"配置有效：{report.endpoints} 个端点，{report.cases} 条用例。")

    if report.config_loaded:
        if report.environment:
            lines.append("环境变量：")
            labels: dict[EnvironmentState, str] = {
                "configured": "已设置",
                "missing": "未设置",
                "invalid": "值无效",
            }
            for item in report.environment:
                lines.append(f"  - 端点 {item.endpoint}：{item.variable} {labels[item.status]}")
        else:
            lines.append("环境变量：无")
        if report.baseline_path is not None:
            baseline_labels: dict[BaselineState, str] = {
                "valid": "有效",
                "missing": "未建立",
                "invalid": "无效",
                "unchecked": "未检查",
            }
            lines.append(
                f"基线：{baseline_labels[report.baseline_status]}（{report.baseline_path}）"
            )

    for diagnostic in _ordered(report.diagnostics):
        label = "错误" if diagnostic.level == "error" else "告警"
        lines.append(f"{label} [{diagnostic.rule}] {diagnostic.location}：{diagnostic.message}")
    return "\n".join(lines)


def render_validation_json(report: ValidationReport) -> str:
    """Render validation findings as structured JSON."""
    baseline = (
        None
        if report.baseline_path is None
        else {"path": str(report.baseline_path), "status": report.baseline_status}
    )
    document = {
        "config": str(report.config_path),
        "loaded": report.config_loaded,
        "valid": not report.errors,
        "exit_code": report.exit_code,
        "endpoints": report.endpoints,
        "cases": report.cases,
        "environment": [
            {
                "endpoint": item.endpoint,
                "variable": item.variable,
                "status": item.status,
            }
            for item in report.environment
        ],
        "baseline": baseline,
        "diagnostics": [
            {
                "level": item.level,
                "rule": item.rule,
                "location": item.location,
                "message": item.message,
            }
            for item in _ordered(report.diagnostics)
        ],
    }
    return json.dumps(document, ensure_ascii=False, indent=2)


def _ordered(
    diagnostics: tuple[ValidationDiagnostic, ...],
) -> tuple[ValidationDiagnostic, ...]:
    return tuple(sorted(diagnostics, key=lambda item: 0 if item.level == "error" else 1))


def _error_details(error: Exception, source: Path) -> list[tuple[str, str]]:
    lines = [line.strip() for line in str(error).splitlines() if line.strip()]
    if not lines:
        return [(str(source), type(error).__name__)]
    details: list[tuple[str, str]] = []
    for line in lines[1:]:
        location, separator, message = line.partition(": ")
        if separator:
            details.append((f"{source}:{location}", message))
    if details:
        return details
    return [(str(source), " ".join(lines))]
