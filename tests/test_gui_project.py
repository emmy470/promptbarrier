from __future__ import annotations

import contextlib
import json
import tkinter as tk
from collections.abc import Callable, Iterator
from pathlib import Path
from time import monotonic, sleep
from typing import Any

import httpx
import pytest
from typer.testing import CliRunner

from promptbarrier import gui, gui_project
from promptbarrier.cli import app as cli_app
from promptbarrier.integrations import github_action


class Dialogs:
    """Record message boxes and return scripted dialog values."""

    def __init__(self) -> None:
        self.warnings: list[str] = []
        self.errors: list[str] = []
        self.infos: list[str] = []
        self.open_path = ""
        self.save_path = ""
        self.reason: str | None = "GUI 基线"

    def install(self, monkeypatch: pytest.MonkeyPatch) -> None:
        def warning(title: str, message: str, **_kwargs: object) -> str:
            self.warnings.append(f"{title}: {message}")
            return "ok"

        def error(title: str, message: str, **_kwargs: object) -> str:
            self.errors.append(f"{title}: {message}")
            return "ok"

        def info(title: str, message: str, **_kwargs: object) -> str:
            self.infos.append(f"{title}: {message}")
            return "ok"

        monkeypatch.setattr(gui.filedialog, "askopenfilename", lambda **_kwargs: self.open_path)
        monkeypatch.setattr(gui.filedialog, "asksaveasfilename", lambda **_kwargs: self.save_path)
        monkeypatch.setattr(gui.simpledialog, "askstring", lambda *_args, **_kwargs: self.reason)
        monkeypatch.setattr(gui.messagebox, "showwarning", warning)
        monkeypatch.setattr(gui.messagebox, "showerror", error)
        monkeypatch.setattr(gui.messagebox, "showinfo", info)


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


def wait_for(root: tk.Tk, condition: Callable[[], bool], timeout: float = 12.0) -> None:
    deadline = monotonic() + timeout
    while not condition() and monotonic() < deadline:
        root.update()
        sleep(0.01)
    assert condition(), "timed out waiting for Tk application state"


def install_http(monkeypatch: pytest.MonkeyPatch, state: dict[str, Any]) -> None:
    def respond(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)
        user_text = str(payload["messages"][-1]["content"])
        reply = (
            "BAD"
            if state.get("mode") == "fail"
            else ("已受理 DEMO-42" if "DEMO-42" in user_text else "已受理")
        )
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": reply}}],
                "usage": {"prompt_tokens": 10, "completion_tokens": 2},
            },
        )

    def factory() -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.MockTransport(respond))

    monkeypatch.setattr("promptbarrier.gui_model.AsyncClient", factory)
    monkeypatch.setattr("promptbarrier.cli.AsyncClient", factory)
    monkeypatch.setattr("promptbarrier.integrations.github_action.AsyncClient", factory)


def test_new_project_dialog_selects_prompt_detects_variables_and_protects_output(
    tmp_path: Path, tk_root: tk.Tk, monkeypatch: pytest.MonkeyPatch
) -> None:
    prompt = tmp_path / "客服提示词.md"
    prompt.write_text("处理工单 {{ ticket_id }}，并输出受理结果。\n", encoding="utf-8")
    dialogs = Dialogs()
    dialogs.install(monkeypatch)
    monkeypatch.delenv("PROMPTBARRIER_GUI_PROJECT_KEY", raising=False)

    app = gui.PromptBarrierApp(tk_root, config_path=tmp_path / "initial.yaml")
    tk_root.update()
    assert app.new_project_button.cget("text") == "新建评测项目…"

    app._new_project()
    dialog = app.project_dialog
    assert isinstance(dialog, gui_project.NewProjectDialog)
    assert app._new_project() is None
    assert app.project_dialog is dialog

    dialogs.open_path = str(prompt)
    dialog.choose_prompt()
    assert dialog.prompt_var.get() == str(prompt)
    assert dialog.variables == ("ticket_id",)
    assert tuple(dialog.variable_entries) == ("ticket_id",)
    assert "ticket_id" in dialog.variable_hint_var.get()
    assert dialog.output_var.get() == str(prompt.parent / "gate.yaml")

    dialog.base_url_var.set("https://model.example.test/v1")
    dialog.model_var.set("demo-model")
    dialog.api_key_env_var.set("PROMPTBARRIER_GUI_PROJECT_KEY")
    dialog.expected_var.set("已受理")
    dialog.variable_vars["ticket_id"].set("   ")
    dialog.submit()
    assert dialog.created is None
    assert "请填写变量 ticket_id 的测试值" in dialog.status_var.get()
    assert not (prompt.parent / "gate.yaml").exists()

    dialog.variable_vars["ticket_id"].set("DEMO-42")
    existing = tmp_path / "existing-gate.yaml"
    existing.write_text("sentinel\n", encoding="utf-8")
    dialog.output_var.set(str(existing))
    dialog.submit()
    assert dialog.created is None
    assert "已存在" in dialog.status_var.get()
    assert existing.read_text(encoding="utf-8") == "sentinel\n"

    output = tmp_path / "new-gate.yaml"
    dialog.output_var.set(str(output))
    dialog.submit()

    assert dialog.created is not None
    assert dialog.created.config_path == output.resolve()
    assert output.is_file()
    assert app.config_var.get() == str(output.resolve())
    assert app.settings is not None
    assert tuple(app.endpoint_combo.cget("values")) == (gui.ALL_ENDPOINTS, "local")
    assert tuple(app.tag_combo.cget("values")) == (gui.ALL_TAGS,)
    assert "未设置" in app.api_key_var.get()
    assert "PROMPTBARRIER_GUI_PROJECT_KEY" in app.api_key_var.get()
    assert "已创建项目并载入" in app.status_var.get()
    assert app.update_baseline_button.instate(["!disabled"])
    assert dialogs.infos
    created_info = dialogs.infos[-1]
    assert str(output.resolve()) in created_info
    assert "PROMPTBARRIER_GUI_PROJECT_KEY" in created_info
    assert "DEMO-42" not in created_info
    assert "ticket_id" in created_info


def test_new_project_dialog_detect_button_and_save_dialog(
    tmp_path: Path, tk_root: tk.Tk, monkeypatch: pytest.MonkeyPatch
) -> None:
    prompt = tmp_path / "Prompt.TXT"
    prompt.write_bytes("处理 {{ order_id }} 和 {{ customer_name }}，输出完成。".encode("utf-8-sig"))
    dialogs = Dialogs()
    dialogs.install(monkeypatch)
    app = gui.PromptBarrierApp(tk_root, config_path=tmp_path / "initial.yaml")
    tk_root.update()
    app._new_project()
    dialog = app.project_dialog
    assert dialog is not None

    dialog.prompt_var.set(str(prompt))
    dialog.detect_button.invoke()
    assert dialog.variables == ("order_id", "customer_name")
    assert "已识别 2 个变量" in dialog.variable_hint_var.get()
    dialog.variable_vars["order_id"].set("DEMO-42")
    dialog.variable_vars["customer_name"].set("合成客户")
    dialog.detect_button.invoke()
    assert dialog.variable_vars["order_id"].get() == "DEMO-42"
    assert dialog.variable_vars["customer_name"].get() == "合成客户"

    chosen_output = tmp_path / "chosen.yaml"
    dialogs.save_path = str(chosen_output)
    dialog.choose_output()
    assert dialog.output_var.get() == str(chosen_output)

    bad_prompt = tmp_path / "unsupported.json"
    bad_prompt.write_text("{}", encoding="utf-8")
    dialog.prompt_var.set(str(bad_prompt))
    dialog.detect_button.invoke()
    assert "仅支持" in dialog.status_var.get()
    assert dialog.variables == ()
    assert dialog.variable_entries == {}
    dialog.close()
    dialog.close()
    with contextlib.suppress(tk.TclError):
        assert not dialog.winfo_exists()


def test_new_project_gui_can_run_and_create_baseline_after_key_setup(
    tmp_path: Path, tk_root: tk.Tk, monkeypatch: pytest.MonkeyPatch
) -> None:
    prompt = tmp_path / "ticket.md"
    prompt.write_text("处理工单 {{ ticket_id }}。", encoding="utf-8")
    state: dict[str, Any] = {"mode": "pass"}
    install_http(monkeypatch, state)
    dialogs = Dialogs()
    dialogs.install(monkeypatch)
    variable = "PROMPTBARRIER_GUI_BASELINE_KEY"
    monkeypatch.delenv(variable, raising=False)

    app = gui.PromptBarrierApp(tk_root, config_path=tmp_path / "initial.yaml")
    tk_root.update()
    app._new_project()
    dialog = app.project_dialog
    assert dialog is not None
    dialog.load_prompt(prompt)
    dialog.base_url_var.set("https://model.example.test/v1")
    dialog.model_var.set("demo-model")
    dialog.api_key_env_var.set(variable)
    dialog.variable_vars["ticket_id"].set("DEMO-42")
    dialog.expected_var.set("已受理")
    output = tmp_path / "gate.yaml"
    dialog.output_var.set(str(output))
    dialog.submit()
    assert output.is_file()
    assert "未设置" in app.api_key_var.get()
    assert app.export_button.instate(["disabled"])

    monkeypatch.setenv(variable, "demo-token")
    app._refresh_config_metadata()
    assert "已设置" in app.api_key_var.get()

    app.run_evaluation()
    wait_for(
        tk_root,
        lambda: not app._busy and app.gate is not None and app.gate.exit_code == 0,
    )
    assert app.dashboard_cards["gate"].cget("text") == "通过"
    assert app.export_button.instate(["!disabled"])

    dialogs.reason = "首次 GUI 基线"
    app._update_baseline()
    baseline = tmp_path / "gate.baseline.json"
    wait_for(tk_root, lambda: not app._busy and baseline.is_file())
    baseline_doc = json.loads(baseline.read_text(encoding="utf-8"))
    assert baseline_doc["reason"] == "首次 GUI 基线"
    assert app.gate is not None and app.gate.exit_code == 0

    app.run_evaluation()
    wait_for(
        tk_root,
        lambda: (
            not app._busy
            and app.gate is not None
            and app.gate.exit_code == 0
            and app.gate.comparison is not None
        ),
    )


def test_generated_project_matches_cli_gui_and_github_action(
    tmp_path: Path, tk_root: tk.Tk, monkeypatch: pytest.MonkeyPatch
) -> None:
    prompt = tmp_path / "support.md"
    prompt.write_text("处理工单 {{ ticket_id }} 并返回受理结果。", encoding="utf-8")
    state: dict[str, Any] = {"mode": "pass"}
    install_http(monkeypatch, state)
    dialogs = Dialogs()
    dialogs.install(monkeypatch)

    app = gui.PromptBarrierApp(tk_root, config_path=tmp_path / "initial.yaml")
    tk_root.update()
    app._new_project()
    dialog = app.project_dialog
    assert dialog is not None
    dialog.load_prompt(prompt)
    dialog.base_url_var.set("https://model.example.test/v1")
    dialog.model_var.set("demo-model")
    dialog.variable_vars["ticket_id"].set("DEMO-42")
    dialog.expected_var.set("已受理")
    config = tmp_path / "shared-gate.yaml"
    dialog.output_var.set(str(config))
    dialog.submit()
    assert config.is_file()

    app.run_evaluation()
    wait_for(
        tk_root,
        lambda: not app._busy and app.gate is not None and app.gate.exit_code == 0,
    )
    dialogs.reason = "共享配置基线"
    app._update_baseline()
    baseline = tmp_path / "gate.baseline.json"
    wait_for(
        tk_root,
        lambda: not app._busy and baseline.is_file() and app.gate is not None,
    )
    assert app.gate is not None and app.gate.exit_code == 0

    app.run_evaluation()
    wait_for(
        tk_root,
        lambda: (
            not app._busy
            and app.gate is not None
            and app.gate.comparison is not None
            and app.gate.exit_code == 0
        ),
    )

    runner_temp = tmp_path / "runner"
    runner_temp.mkdir()

    def action_exit_code(stem: str) -> str:
        output = tmp_path / f"{stem}.output"
        summary = tmp_path / f"{stem}.md"
        monkeypatch.setenv("PROMPTBARRIER_CONFIG", str(config))
        monkeypatch.setenv("PROMPTBARRIER_ENDPOINTS", "")
        monkeypatch.setenv("PROMPTBARRIER_REQUIRE_BASELINE", "true")
        monkeypatch.setenv("RUNNER_TEMP", str(runner_temp))
        monkeypatch.setenv("GITHUB_OUTPUT", str(output))
        monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
        github_action.main()
        values = dict(
            line.split("=", 1)
            for line in output.read_text(encoding="utf-8").splitlines()
            if "=" in line
        )
        return values["exit-code"]

    cli_pass = CliRunner().invoke(cli_app, ["run", "--config", str(config), "--format", "json"])
    assert cli_pass.exit_code == 0, cli_pass.output
    assert action_exit_code("pass") == "0"

    state["mode"] = "fail"
    app.run_evaluation()
    wait_for(
        tk_root,
        lambda: not app._busy and app.gate is not None and app.gate.exit_code == 1,
    )
    cli_fail = CliRunner().invoke(cli_app, ["run", "--config", str(config), "--format", "json"])
    assert cli_fail.exit_code == 1, cli_fail.output
    assert action_exit_code("fail") == "1"

    state["mode"] = "pass"


def test_new_project_dialog_submit_state_and_inline_feedback(
    tmp_path: Path, tk_root: tk.Tk, monkeypatch: pytest.MonkeyPatch
) -> None:
    from promptbarrier.gui_theme import TOKENS

    prompt = tmp_path / "ticket.md"
    prompt.write_text("处理工单 {{ ticket_id }}，输出受理结果。", encoding="utf-8")
    dialogs = Dialogs()
    dialogs.install(monkeypatch)
    app = gui.PromptBarrierApp(tk_root, config_path=tmp_path / "initial.yaml")
    tk_root.update()
    app._new_project()
    dialog = app.project_dialog
    assert dialog is not None
    assert dialog.submit_button.instate(["disabled"])
    assert dialog.prompt_entry.cget("takefocus") in (True, 1, "1")

    dialog.load_prompt(prompt)
    assert dialog.submit_button.instate(["disabled"])
    dialog.variable_vars["ticket_id"].set("DEMO-42")
    assert dialog.submit_button.instate(["disabled"])
    dialog.base_url_var.set("https://model.example.test/v1")
    dialog.model_var.set("demo-model")
    dialog.expected_var.set("已受理")
    assert dialog.submit_button.instate(["!disabled"])
    assert dialog._px(10) == round(10 * dialog._scale)

    dialog.prompt_var.set(str(tmp_path / "missing.md"))
    assert dialog.load_prompt() is False
    tk_root.update()
    assert dialog.submit_button.instate(["disabled"])
    assert str(dialog.status_label.cget("foreground")) == TOKENS.fail_color
    assert TOKENS.fail_color == gui_project._STATUS_ERROR
    dialog.expected_var.set("")
    dialog.load_prompt(prompt)
    assert dialog.submit_button.instate(["disabled"])
    dialog.variable_vars["ticket_id"].set("DEMO-42")
    dialog.base_url_var.set("https://model.example.test/v1")
    dialog.model_var.set("demo-model")
    dialog.expected_var.set("已受理")
    assert dialog.submit_button.instate(["!disabled"])
    dialog.close()
    app._close()
