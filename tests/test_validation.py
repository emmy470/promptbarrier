from __future__ import annotations

import contextlib
import json
import tkinter as tk
from collections.abc import Callable, Iterator
from pathlib import Path
from time import monotonic, sleep
from typing import Any, Literal

import httpx
import pytest
import yaml
from typer.testing import CliRunner

from promptbarrier import gui
from promptbarrier.assertions import AssertionResult
from promptbarrier.baseline.store import baseline_path, build_baseline, write_baseline
from promptbarrier.cli import app
from promptbarrier.config import load_config
from promptbarrier.runner.evaluation import CaseResult
from promptbarrier.runner.executor import ExecutionResult
from promptbarrier.runner.providers import Completion
from promptbarrier.validation import (
    environment_state,
    render_validation_json,
    render_validation_text,
    validate_config,
)


@pytest.fixture
def tk_root() -> Iterator[tk.Tk]:
    try:
        root = tk.Tk()
    except tk.TclError as exc:
        pytest.skip(f"Tk display unavailable: {exc}")
    root.withdraw()
    try:
        yield root
    finally:
        with contextlib.suppress(tk.TclError):
            root.destroy()


def wait_for(root: tk.Tk, condition: Callable[[], bool], timeout: float = 10.0) -> None:
    deadline = monotonic() + timeout
    while not condition() and monotonic() < deadline:
        root.update()
        sleep(0.01)
    assert condition(), "timed out waiting for the Tk application state"


def endpoint_document(
    *,
    name: str = "candidate",
    api_key_env: str | None = None,
    price_in: float | None = 0.001,
    price_out: float | None = 0.0,
) -> dict[str, Any]:
    endpoint: dict[str, Any] = {
        "name": name,
        "provider": "openai-compatible",
        "base_url": f"https://{name}.example.test/v1",
        "model": "synthetic-model",
    }
    if api_key_env is not None:
        endpoint["api_key_env"] = api_key_env
    if price_in is not None:
        endpoint["price_per_1k_input"] = price_in
    if price_out is not None:
        endpoint["price_per_1k_output"] = price_out
    return endpoint


def case_document(
    *,
    case_id: str = "case-1",
    content: str = "synthetic prompt",
    expected: str = "OK",
) -> dict[str, Any]:
    return {
        "id": case_id,
        "input": {"messages": [{"role": "user", "content": content}]},
        "assert": {"type": "exact", "value": expected},
    }


def write_gate(
    path: Path,
    *,
    endpoints: list[dict[str, Any]] | None = None,
    cases: list[dict[str, Any]] | None = None,
    thresholds: dict[str, Any] | None = None,
    baseline: str | None = None,
) -> Path:
    document: dict[str, Any] = {
        "version": 1,
        "defaults": {"concurrency": 1},
        "endpoints": endpoints if endpoints is not None else [endpoint_document()],
        "cases": cases if cases is not None else [case_document()],
    }
    if thresholds is not None:
        document["thresholds"] = thresholds
    if baseline is not None:
        document["baseline"] = baseline
    path.write_text(
        yaml.safe_dump(document, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )
    return path


def test_validation_accepts_valid_config_without_requests_or_writes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = write_gate(tmp_path / "gate.yaml")
    before = sorted(path.name for path in tmp_path.iterdir())

    monkeypatch.setattr(
        "promptbarrier.runner.executor.execute",
        lambda *_args, **_kwargs: pytest.fail("离线检查不应执行模型请求"),
    )
    monkeypatch.setattr(
        "promptbarrier.baseline.store.write_baseline",
        lambda *_args, **_kwargs: pytest.fail("离线检查不应写入基线"),
    )

    report = validate_config(config)

    assert report.config_loaded is True
    assert report.endpoints == 1
    assert report.cases == 1
    assert report.environment == ()
    assert report.baseline_status == "missing"
    assert report.exit_code == 0
    assert [(item.rule, item.level) for item in report.diagnostics] == [
        ("baseline_missing", "warning")
    ]
    assert sorted(path.name for path in tmp_path.iterdir()) == before

    text = render_validation_text(report)
    assert "配置有效：1 个端点，1 条用例，1 个告警。" in text
    assert "环境变量：无" in text
    assert "基线：未建立" in text
    assert "告警 [baseline_missing]" in text

    cli_text = CliRunner().invoke(app, ["validate", "--config", str(config)])
    assert cli_text.exit_code == 0, cli_text.output
    assert "配置有效" in cli_text.stdout
    assert "尚未建立基线" in cli_text.stdout

    cli_json = CliRunner().invoke(app, ["validate", "--config", str(config), "--format", "json"])
    assert cli_json.exit_code == 0, cli_json.output
    document = json.loads(cli_json.stdout)
    assert document == json.loads(render_validation_json(report))
    assert document["loaded"] is True
    assert document["valid"] is True
    assert document["exit_code"] == 0
    assert document["baseline"]["status"] == "missing"
    assert sorted(path.name for path in tmp_path.iterdir()) == before


def test_validation_rejects_config_fields_and_unsafe_references(tmp_path: Path) -> None:
    invalid = write_gate(
        tmp_path / "invalid.yaml",
        endpoints=[{**endpoint_document(), "model": ""}],
        cases=[
            {
                "id": "case-1",
                "input": {"messages": [{"role": "user", "content": "synthetic"}]},
                "assert": {"type": "contains"},
            }
        ],
    )
    report = validate_config(invalid)
    assert report.config_loaded is False
    assert report.exit_code == 2
    locations = [item.location for item in report.errors]
    assert any(location.endswith("endpoints[0].model") for location in locations)
    assert any(location.endswith("cases[0].assert.value") for location in locations)
    cli_invalid = CliRunner().invoke(app, ["validate", "--config", str(invalid)])
    assert cli_invalid.exit_code == 2
    assert "endpoints[0].model" in cli_invalid.output
    assert "cases[0].assert.value" in cli_invalid.output

    duplicate = tmp_path / "duplicate.yaml"
    duplicate.write_text("version: 1\nversion: 1\n", encoding="utf-8")
    duplicate_report = validate_config(duplicate)
    assert duplicate_report.exit_code == 2
    assert duplicate_report.errors[0].rule == "config"
    assert "YAML 字段重复" in duplicate_report.errors[0].message
    assert str(duplicate) in duplicate_report.errors[0].location

    unsafe = write_gate(
        tmp_path / "unsafe.yaml",
        cases=[
            {
                "id": "case-1",
                "input": {"messages": [{"role": "user", "content_file": "../outside.md"}]},
                "assert": {"type": "exact", "value": "OK"},
            }
        ],
    )
    unsafe_report = validate_config(unsafe)
    assert unsafe_report.exit_code == 2
    assert any(
        item.location.endswith("cases[0].input.messages[0].content_file")
        and "不能使用 .." in item.message
        for item in unsafe_report.errors
    )

    missing = validate_config(tmp_path / "missing.yaml")
    assert missing.config_loaded is False
    assert missing.exit_code == 2
    assert str(tmp_path / "missing.yaml") in missing.errors[0].location


def test_validation_environment_status_never_discloses_secret(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    variable = "PROMPTBARRIER_VALIDATE_SECRET"
    config = write_gate(
        tmp_path / "gate.yaml",
        endpoints=[endpoint_document(api_key_env=variable)],
    )
    secret = "TOKEN-9f3a-SENSITIVE"

    monkeypatch.delenv(variable, raising=False)
    assert environment_state(variable) == "missing"
    missing = validate_config(config)
    assert missing.exit_code == 2
    assert missing.environment[0].status == "missing"
    assert [(item.rule, item.location) for item in missing.errors] == [
        ("env_missing", "endpoints[0].api_key_env")
    ]
    missing_text = render_validation_text(missing)
    assert variable in missing_text and "未设置" in missing_text
    missing_cli = CliRunner().invoke(app, ["validate", "--config", str(config), "--format", "json"])
    assert missing_cli.exit_code == 2
    assert secret not in missing_cli.output

    monkeypatch.setenv(variable, "   ")
    assert validate_config(config).environment[0].status == "missing"

    invalid_value = f"{secret} with-space"
    monkeypatch.setenv(variable, invalid_value)
    assert environment_state(variable) == "invalid"
    invalid = validate_config(config)
    assert invalid.exit_code == 2
    assert invalid.environment[0].status == "invalid"
    assert invalid.errors[0].rule == "env_invalid"
    invalid_cli = CliRunner().invoke(app, ["validate", "--config", str(config)])
    assert invalid_cli.exit_code == 2
    assert variable in invalid_cli.output
    assert invalid_value not in invalid_cli.output
    assert secret not in invalid_cli.output

    monkeypatch.setenv(variable, f"  {secret}  ")
    assert environment_state(variable) == "configured"
    configured = validate_config(config)
    assert configured.exit_code == 0
    assert configured.environment[0].status == "configured"
    assert [item.rule for item in configured.warnings] == ["baseline_missing"]
    configured_cli = CliRunner().invoke(
        app, ["validate", "--config", str(config), "--format", "json"]
    )
    assert configured_cli.exit_code == 0
    assert secret not in configured_cli.output
    report = json.loads(configured_cli.stdout)
    assert report["environment"] == [
        {"endpoint": "candidate", "variable": variable, "status": "configured"}
    ]
    assert "已设置" in render_validation_text(configured)


def test_validation_baseline_presence_validity_and_digest(tmp_path: Path) -> None:
    config = write_gate(tmp_path / "gate.yaml")

    missing = validate_config(config)
    assert missing.exit_code == 0
    assert missing.baseline_status == "missing"
    assert [(item.rule, item.level) for item in missing.diagnostics] == [
        ("baseline_missing", "warning")
    ]

    required = validate_config(config, require_baseline=True)
    assert required.exit_code == 2
    assert required.baseline_status == "missing"
    assert [(item.rule, item.level) for item in required.diagnostics] == [
        ("baseline_missing", "error")
    ]
    cli_required = CliRunner().invoke(
        app, ["validate", "--config", str(config), "--require-baseline"]
    )
    assert cli_required.exit_code == 2
    assert "缺少基线文件" in cli_required.output

    target = baseline_path(config, load_config(config))
    target.write_text("{}", encoding="utf-8")
    corrupted = validate_config(config)
    assert corrupted.exit_code == 2
    assert corrupted.baseline_status == "invalid"
    assert corrupted.errors[0].rule == "baseline_invalid"
    assert str(target) in corrupted.errors[0].location

    settings = load_config(config)
    result = CaseResult(
        ExecutionResult("case-1", "candidate", 1, 10.0, Completion("OK"), None),
        "pass",
        assertion=AssertionResult(True),
    )
    write_baseline(target, build_baseline(settings, [result]))
    valid = validate_config(config, require_baseline=True)
    assert valid.exit_code == 0
    assert valid.baseline_status == "valid"
    assert "基线：有效" in render_validation_text(valid)

    settings.cases[0].description = "changed definition"
    config.write_text(
        yaml.safe_dump(
            {
                "version": 1,
                "endpoints": [endpoint_document()],
                "cases": [{**case_document(), "description": "changed definition"}],
            },
            allow_unicode=True,
            sort_keys=False,
        ),
        encoding="utf-8",
    )
    stale = validate_config(config, require_baseline=True)
    assert stale.exit_code == 0
    assert stale.baseline_status == "valid"
    assert [(item.rule, item.level) for item in stale.warnings] == [
        ("baseline_digest_changed", "warning")
    ]


@pytest.mark.parametrize(
    ("thresholds", "price_in", "price_out", "expected_fields"),
    [
        ({"max_case_cost_usd": 0.01}, 0.001, None, ["price_per_1k_output"]),
        (
            {"max_total_cost_increase_pct": 20},
            None,
            None,
            ["price_per_1k_input", "price_per_1k_output"],
        ),
        ({"max_p95_latency_ms": 1000}, None, None, None),
        (
            {"max_case_cost_usd": 0.01},
            0.001,
            0.002,
            None,
        ),
    ],
)
def test_validation_warns_when_cost_gates_lack_prices(
    tmp_path: Path,
    thresholds: dict[str, float],
    price_in: float | None,
    price_out: float | None,
    expected_fields: list[str] | None,
) -> None:
    config = write_gate(
        tmp_path / "gate.yaml",
        endpoints=[endpoint_document(price_in=price_in, price_out=price_out)],
        thresholds=thresholds,
    )
    report = validate_config(config)
    pricing = [item for item in report.warnings if item.rule == "pricing_missing"]
    if expected_fields is None:
        assert pricing == []
        return
    assert report.exit_code == 0
    assert len(pricing) == 1
    assert pricing[0].level == "warning"
    assert pricing[0].location == f"endpoints[0].{expected_fields[0]}"
    for field in expected_fields:
        assert field in pricing[0].message


def test_gui_validation_reports_issues_without_changing_run_or_baseline(
    tmp_path: Path, tk_root: tk.Tk, monkeypatch: pytest.MonkeyPatch
) -> None:
    variable = "PROMPTBARRIER_GUI_VALIDATE_KEY"
    secret = "GUI-SECRET-8b7c"
    monkeypatch.delenv(variable, raising=False)
    config = write_gate(
        tmp_path / "gate.yaml",
        endpoints=[endpoint_document(api_key_env=variable, price_out=None)],
        thresholds={"max_case_cost_usd": 0.01},
    )

    def respond(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": "OK"}}],
                "usage": {"prompt_tokens": 10, "completion_tokens": 2},
            },
        )

    monkeypatch.setattr(
        "promptbarrier.gui_model.AsyncClient",
        lambda: httpx.AsyncClient(transport=httpx.MockTransport(respond)),
    )
    monkeypatch.setattr(gui.filedialog, "askopenfilename", lambda **_kwargs: str(config))
    monkeypatch.setattr(gui.messagebox, "showinfo", lambda *_args, **_kwargs: "ok")
    errors: list[str] = []
    monkeypatch.setattr(
        gui.messagebox,
        "showerror",
        lambda *args, **_kwargs: errors.append(": ".join(map(str, args))) or "ok",
    )
    monkeypatch.setattr(gui.messagebox, "showwarning", lambda *_args, **_kwargs: "ok")

    app = gui.PromptBarrierApp(tk_root, config_path=config)
    tk_root.update()
    app.run_evaluation()
    wait_for(tk_root, lambda: not app._busy and app.gate is not None)
    assert app.gate.exit_code == 2
    gate_before = app.gate
    results_before = app.results
    controller_before = app.controller
    case_items_before = app.case_tree.get_children()
    baseline_file = tmp_path / "gate.baseline.json"
    assert not baseline_file.exists()

    app._validate_config()
    wait_for(
        tk_root,
        lambda: not app._busy and app.issue_title_var.get().startswith("配置检查"),
    )
    assert "1 个错误" in app.issue_title_var.get()
    assert "2 个告警" in app.issue_title_var.get()
    assert "配置检查未通过" in app.status_var.get()
    values = [app.issue_tree.item(item, "values") for item in app.issue_tree.get_children()]
    rules = {row[1] for row in values}
    assert {"env_missing", "baseline_missing", "pricing_missing"} <= rules
    assert app.gate is gate_before
    assert app.results == results_before
    assert app.controller is controller_before
    assert app.case_tree.get_children() == case_items_before
    assert not baseline_file.exists()
    assert variable in "\n".join(str(value) for row in values for value in row)

    app._set_busy(True)
    assert app.validate_button.instate(["disabled"])
    app._set_busy(False)
    assert app.validate_button.instate(["!disabled"])

    monkeypatch.setenv(variable, secret)
    app._validate_config()
    wait_for(
        tk_root,
        lambda: not app._busy and "配置检查通过" in app.status_var.get(),
    )
    assert app.issue_title_var.get() == "配置检查 · 通过（2 个告警）"
    values = [app.issue_tree.item(item, "values") for item in app.issue_tree.get_children()]
    assert any(row[1] == "环境变量" and row[3] == "已设置" and variable in row[2] for row in values)
    assert secret not in repr(values)
    assert not errors
    assert not baseline_file.exists()


def test_validation_helpers_cover_unloaded_and_ordered_diagnostics(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    variable = "PROMPTBARRIER_VALIDATE_ORDER"
    config = write_gate(
        tmp_path / "gate.yaml",
        endpoints=[endpoint_document(api_key_env=variable)],
    )
    monkeypatch.delenv(variable, raising=False)
    report = validate_config(config, require_baseline=True)
    ordered = json.loads(render_validation_json(report))
    levels: list[Literal["error", "warning"]] = [item["level"] for item in ordered["diagnostics"]]
    assert levels == ["error", "error"]
    missing = validate_config(tmp_path / "absent.yaml")
    text = render_validation_text(missing)
    assert "加载" not in text or "配置检查未通过" in text
    assert missing.baseline_path is None
    assert missing.baseline_status == "unchecked"
