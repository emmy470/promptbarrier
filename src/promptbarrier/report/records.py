"""Read the display fields of a saved run without loading prompts or re-evaluating it."""

from collections.abc import Sequence
from pathlib import Path
from typing import Literal, Self

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    NonNegativeFloat,
    NonNegativeInt,
    PositiveInt,
    ValidationError,
    field_validator,
    model_validator,
)

from promptbarrier.baseline.diff import GateResult
from promptbarrier.config import ConfigError
from promptbarrier.files import replace_text
from promptbarrier.json_output import decode_json_output
from promptbarrier.models import BaselineTokens, NonBlank, UnitFraction
from promptbarrier.report.common import status_counts
from promptbarrier.report.json_report import json_result
from promptbarrier.runner.evaluation import CaseResult
from promptbarrier.sampling import CaseStatus, sampled_status

LAST_REPORT = Path(".promptbarrier/last.json")


class _Record(BaseModel):
    # Only fields used for display are read. Extra JSON fields never reach the renderers.
    model_config = ConfigDict(strict=True, allow_inf_nan=False, extra="ignore")


class AssertionRecord(_Record):
    number: PositiveInt
    type: NonBlank
    status: Literal["pass", "fail", "error"]
    score: UnitFraction | None = None
    reason: str | None = None
    error_kind: str | None = None


class Observation(_Record):
    endpoint: NonBlank
    status: CaseStatus
    latency_ms: NonNegativeFloat
    reason: str | None = None
    tokens: BaselineTokens | None = None
    expect: Literal["pass", "fail"] = "pass"
    assertions: list[AssertionRecord] = Field(default_factory=list)

    @model_validator(mode="after")
    def check_assertion_order(self) -> Self:
        if any(item.number != n for n, item in enumerate(self.assertions, 1)):
            raise ValueError("断言编号与顺序不一致")
        return self


class SampleRecord(Observation):
    sample: PositiveInt


class CaseRecord(Observation):
    case_id: NonBlank
    samples: list[SampleRecord] = Field(default_factory=list)
    sample_count: PositiveInt | None = None
    passed_samples: NonNegativeInt | None = None
    sample_pass_rate: UnitFraction | None = None

    @property
    def observations(self) -> Sequence[Observation]:
        return self.samples or (self,)

    @property
    def sample_fraction(self) -> str:
        passed = self.passed_samples if self.samples else int(self.status == "pass")
        return f"{passed}/{len(self.observations)}"

    @model_validator(mode="after")
    def check_samples(self) -> Self:
        if not self.samples:
            metadata = (self.sample_count, self.passed_samples, self.sample_pass_rate)
            if self.status == "flaky" or any(item is not None for item in metadata):
                raise ValueError("缺少逐样本结果")
            return self

        total = len(self.samples)
        if self.sample_count != total or total < 2 or self.assertions:
            raise ValueError("样本数或逐样本断言位置无效")
        for index, item in enumerate(self.samples, 1):
            if item.sample != index or item.endpoint != self.endpoint or item.status == "flaky":
                raise ValueError("样本编号、端点或状态无效")
        passed = sum(item.status == "pass" for item in self.samples)
        if self.passed_samples != passed or self.sample_pass_rate != passed / total:
            raise ValueError("样本通过数或通过率与样本明细不一致")
        if self.status != sampled_status([item.status for item in self.samples]):
            raise ValueError("用例状态与样本明细不一致")
        return self


class Report(_Record):
    summary: dict[str, NonNegativeInt]
    results: list[CaseRecord]
    gate: GateResult | None = None

    @classmethod
    def from_results(
        cls, results: Sequence[CaseResult], summary: dict[str, int], gate: GateResult | None
    ) -> Self:
        # Live callers may render partial result sets. Validate totals only on imported files.
        return cls.model_construct(
            summary=summary,
            results=[CaseRecord.model_validate(json_result(case)) for case in results],
            gate=gate,
        )

    @property
    def sampled(self) -> bool:
        return "flaky" in self.summary

    @field_validator("gate", mode="before")
    @classmethod
    def check_exit_code(cls, value: object) -> object:
        if isinstance(value, dict) and type(value.get("exit_code")) is not int:
            raise ValueError("门禁退出码须为整数")
        return value

    @model_validator(mode="after")
    def check_totals(self) -> Self:
        if not self.results and (self.gate is None or self.gate.exit_code != 2):
            raise ValueError("报告缺少评测结果")
        expected = status_counts(
            (case.status for case in self.results),
            sampled=any(case.samples for case in self.results),
        )
        if self.summary != expected:
            raise ValueError("报告汇总与用例明细不一致")
        if len({(case.endpoint, case.case_id) for case in self.results}) != len(self.results):
            raise ValueError("端点和用例组合重复")
        if self.gate and self.gate.exit_code in (0, 1):
            if set(self.gate.endpoints) != {case.endpoint for case in self.results}:
                raise ValueError("门禁端点与评测结果不一致")
            blocked = any(issue.level == "fail" for issue in self.gate.issues)
            if self.gate.exit_code != int(blocked) or self.summary["error"]:
                raise ValueError("门禁退出码与诊断不一致")
        return self


class DemoScenarioReport(Report):
    title: NonBlank
    exit_code: int
    gate: GateResult


class _DemoSummary(_Record):
    exit_codes: list[int]


class _DemoReport(_Record):
    scenarios: list[DemoScenarioReport] = Field(min_length=1)
    summary: _DemoSummary

    @model_validator(mode="after")
    def check_scenarios(self) -> Self:
        codes = [item.gate.exit_code for item in self.scenarios]
        recorded = [item.exit_code for item in self.scenarios]
        if self.summary.exit_codes != codes or recorded != codes:
            raise ValueError("演示退出码与场景结果不一致")
        return self


def load_reports(path: Path) -> Sequence[Report]:
    """Accept run/desktop/Action JSON or the packaged demo's scenario collection."""
    try:
        payload = path.read_text(encoding="utf-8-sig")
    except FileNotFoundError:
        hint = "，请先执行 run --save-last" if path == LAST_REPORT else ""
        raise ConfigError(f"评测报告 {path} 不存在{hint}") from None
    except UnicodeError:
        raise ConfigError(f"评测报告 {path} 须使用 UTF-8 编码") from None
    except (ValueError, OSError):
        raise ConfigError(f"无法读取评测报告 {path}") from None

    try:
        data = decode_json_output(payload)
        if isinstance(data, dict) and data.get("synthetic") is True:
            return _DemoReport.model_validate(data, strict=True).scenarios
        return [Report.model_validate(data, strict=True)]
    except ValidationError as exc:
        # Avoid echoing input fragments in diagnostics for a malformed report.
        issue = exc.errors(include_input=False, include_url=False, include_context=False)[0]
        message = issue["msg"].removeprefix("Value error, ")
        raise ConfigError(f"评测报告 {path} 校验失败（{message}）") from None
    except (ValueError, RecursionError, OverflowError):
        raise ConfigError(f"评测报告 {path} 的 JSON 格式无效") from None


def check_last_path(config: Path, baseline: Path) -> None:
    """Reject path collisions before initiating any model requests."""
    try:
        target = LAST_REPORT.resolve()
        if target != Path.cwd() / LAST_REPORT or target in (config.resolve(), baseline.resolve()):
            raise ConfigError("最近报告路径不得指向配置、基线或链接目标")
        if (LAST_REPORT.parent.exists() and not LAST_REPORT.parent.is_dir()) or (
            target.exists() and not target.is_file()
        ):
            raise ConfigError(f"无法写入最近评测报告 {LAST_REPORT}")
    except (OSError, RuntimeError):
        raise ConfigError(f"无法解析最近报告路径 {LAST_REPORT}") from None


def save_last_report(payload: str) -> None:
    try:
        replace_text(LAST_REPORT, payload + "\n")
    except (OSError, ValueError):
        raise ConfigError(f"无法写入最近评测报告 {LAST_REPORT}") from None
