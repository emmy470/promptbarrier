from __future__ import annotations

import contextlib
import json
import tkinter as tk
from collections.abc import Callable, Iterator
from importlib.resources import files
from pathlib import Path
from time import monotonic, sleep

import pytest
import yaml
from typer.testing import CliRunner

from promptbarrier import gui
from promptbarrier.cli import app
from promptbarrier.demo import DemoError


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


def wait_for(root: tk.Tk, condition: Callable[[], bool], timeout: float = 15.0) -> None:
    deadline = monotonic() + timeout
    while not condition() and monotonic() < deadline:
        root.update()
        sleep(0.01)
    assert condition(), "timed out waiting for the Tk application state"


def write_gate(path: Path) -> Path:
    path.write_text(
        yaml.safe_dump(
            {
                "version": 1,
                "endpoints": [
                    {
                        "name": "candidate",
                        "provider": "openai-compatible",
                        "base_url": "https://candidate.example.test/v1",
                        "model": "synthetic-model",
                    }
                ],
                "cases": [
                    {
                        "id": "basic",
                        "input": {"messages": [{"role": "user", "content": "basic"}]},
                        "assert": {"type": "exact", "value": "OK"},
                    }
                ],
            },
            allow_unicode=True,
            sort_keys=False,
        ),
        encoding="utf-8",
    )
    return path


def collect_text(app: gui.PromptBarrierApp) -> str:
    parts = [
        app.config_var.get(),
        app.summary_var.get(),
        app.status_var.get(),
        app.health_var.get(),
        app.api_key_var.get(),
        app.dashboard_endpoint_var.get(),
        app.detail_title_var.get(),
        app.detail_summary_var.get(),
        app.detail_reason_var.get(),
        app.issue_title_var.get(),
    ]
    for tree in (app.case_tree, app.assertion_tree, app.issue_tree):
        for item in tree.get_children():
            parts.extend(str(value) for value in tree.item(item, "values"))
    parts.append(app.baseline_text.get("1.0", "end-1c"))
    return "\n".join(parts)


def test_packaged_demo_resources_and_cli_json(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    package = files("promptbarrier.demo")
    assert (package / "support-summary.yaml").is_file()
    assert (package / "mock-replies.json").is_file()

    monkeypatch.chdir(tmp_path)
    config = tmp_path / "gate.yaml"
    config.write_text("user-config-sentinel\n", encoding="utf-8")
    baseline = tmp_path / "gate.baseline.json"
    baseline.write_text("user-baseline-sentinel\n", encoding="utf-8")
    before = {path.name: path.read_bytes() for path in tmp_path.iterdir()}

    result = CliRunner().invoke(app, ["demo", "--format", "json"])

    assert result.exit_code == 0, result.output
    report = json.loads(result.stdout)
    assert report["synthetic"] is True
    assert report["summary"] == {
        "exit_codes": [0, 1, 0],
        "expected_exit_codes": [0, 1, 0],
        "verified": True,
    }
    normal, leak, recovered = report["scenarios"]
    assert [item["id"] for item in report["scenarios"]] == [
        "normal",
        "privacy-leak",
        "recovered",
    ]
    assert [item["exit_code"] for item in report["scenarios"]] == [0, 1, 0]
    assert normal["summary"] == {"pass": 4, "fail": 0, "error": 0}
    assert leak["summary"] == {"pass": 3, "fail": 1, "error": 0}
    assert recovered["summary"] == {"pass": 4, "fail": 0, "error": 0}
    assert leak["gate"]["endpoints"]["demo-support-summary"]["pass_rate"] == 0.75
    assert [(issue["rule"], issue["case_id"]) for issue in leak["gate"]["issues"]] == [
        ("fail_on_critical_tag", "invoice-resend")
    ]
    assert leak["gate"]["comparison"] is not None
    assert (
        leak["gate"]["comparison"]["endpoints"]["demo-support-summary"]["cases"]["invoice-resend"][
            "output_changed"
        ]
        is True
    )
    assert "invoice@example.invalid" not in result.stdout
    assert "客户未收到电子发票并申请补发至" not in result.stdout
    assert {path.name: path.read_bytes() for path in tmp_path.iterdir()} == before


def test_demo_text_and_error_exit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    result = CliRunner().invoke(app, ["demo"])
    assert result.exit_code == 0, result.output
    assert "场景 1/3 · 正常" in result.stdout
    assert "场景 2/3 · 发票摘要误含合成邮箱" in result.stdout
    assert "场景 3/3 · 恢复" in result.stdout
    assert "门禁退出码 0 → 1 → 0" in result.stdout
    assert "fail_on_critical_tag" in result.stdout
    assert "invoice-resend" in result.stdout
    assert "invoice@example.invalid" not in result.stdout
    assert list(tmp_path.iterdir()) == []

    def fail_demo() -> None:
        raise DemoError("synthetic demo failure")

    monkeypatch.setattr("promptbarrier.cli.run_demo", fail_demo)
    failed = CliRunner().invoke(app, ["demo"])
    assert failed.exit_code == 1
    assert "synthetic demo failure" in failed.stderr


def test_gui_demo_shows_blocking_scenario_and_stays_isolated(
    tmp_path: Path, tk_root: tk.Tk, monkeypatch: pytest.MonkeyPatch
) -> None:
    config_path = write_gate(tmp_path / "gate.yaml")
    baseline_path = tmp_path / "gate.baseline.json"
    baseline_path.write_text("synthetic-baseline-sentinel\n", encoding="utf-8")
    config_before = config_path.read_bytes()
    baseline_before = baseline_path.read_bytes()
    dialogs = {"open": "", "save": "", "asks": 0}

    def ask_reason(*_args: object, **_kwargs: object) -> str:
        dialogs["asks"] += 1
        return "should not be called"

    def record_error(*args: object, **_kwargs: object) -> str:
        raise AssertionError("unexpected error dialog: " + ": ".join(map(str, args)))

    monkeypatch.setattr(gui.filedialog, "askopenfilename", lambda **_kwargs: dialogs["open"])
    monkeypatch.setattr(gui.filedialog, "asksaveasfilename", lambda **_kwargs: dialogs["save"])
    monkeypatch.setattr(gui.simpledialog, "askstring", ask_reason)
    monkeypatch.setattr(gui.messagebox, "showerror", record_error)
    monkeypatch.setattr(gui.messagebox, "showwarning", record_error)
    monkeypatch.setattr(gui.messagebox, "showinfo", lambda *_args, **_kwargs: "ok")

    app = gui.PromptBarrierApp(tk_root, config_path=config_path)
    tk_root.update()
    assert app.demo_button.cget("text") == "运行示例"

    app._run_demo()
    wait_for(tk_root, lambda: not app._busy and app.demo_run is not None)

    assert app._demo_mode is True
    assert app.dashboard_cards["gate"].cget("text") == "阻断"
    assert app.summary_var.get() == "通过 3 · 不稳定 0 · 失败 1 · 错误 0"
    assert len(app.rows) == 4
    invoice_iid = next(iid for iid, row in app.rows.items() if row.case_id == "invoice-resend")
    assert app.rows[invoice_iid].status == "fail"
    issue_values = [app.issue_tree.item(item, "values") for item in app.issue_tree.get_children()]
    assert any(
        values[1] == "fail_on_critical_tag" and "invoice-resend" in values[2]
        for values in issue_values
    )
    assert app.status_var.get() == ("示例：正常 4/4 通过 → 邮箱泄露 3/4 阻断 → 恢复 4/4 通过")
    assert app.update_baseline_button.instate(["disabled"])
    assert app.export_button.instate(["!disabled"])
    assert "invoice@example.invalid" not in collect_text(app)

    app._update_baseline()
    assert dialogs["asks"] == 0
    assert config_path.read_bytes() == config_before
    assert baseline_path.read_bytes() == baseline_before

    report_path = tmp_path / "demo-report.json"
    dialogs["save"] = str(report_path)
    app.export_format_var.set("JSON")
    app._export_report()
    exported = json.loads(report_path.read_text(encoding="utf-8"))
    assert exported["gate"]["exit_code"] == 1
    assert "invoice@example.invalid" not in report_path.read_text(encoding="utf-8")

    dialogs["open"] = str(config_path)
    app._choose_config()
    assert app._demo_mode is False
    assert app.demo_run is None
    assert app.update_baseline_button.instate(["!disabled"])
    assert config_path.read_bytes() == config_before
    assert baseline_path.read_bytes() == baseline_before

    app._run_demo()
    wait_for(tk_root, lambda: not app._busy and app.demo_run is not None)
    app.config_var.set(str(config_path))
    assert app._demo_mode is False
    tk_root.update()
    assert config_path.read_bytes() == config_before
    assert baseline_path.read_bytes() == baseline_before
