from __future__ import annotations

import contextlib
import json
import tkinter as tk
from collections.abc import Callable, Iterator
from concurrent.futures import Future
from importlib.metadata import PackageNotFoundError
from pathlib import Path
from time import monotonic, sleep
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
import yaml

from promptbarrier import desktop, gui
from promptbarrier.baseline.diff import GateResult
from promptbarrier.gui_model import GuiController


class Dialogs:
    """Record message boxes and return scripted dialog values."""

    def __init__(self) -> None:
        self.warnings: list[str] = []
        self.errors: list[str] = []
        self.infos: list[str] = []
        self.open_path = ""
        self.save_path = ""
        self.reason: str | None = ""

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


def wait_for(root: tk.Tk, condition: Callable[[], bool], timeout: float = 10.0) -> None:
    deadline = monotonic() + timeout
    while not condition() and monotonic() < deadline:
        root.update()
        sleep(0.01)
    assert condition(), "timed out waiting for the Tk application state"


def write_gate(
    path: Path,
    *,
    api_key_env: str | None = None,
    price: float | None = 0.001,
) -> Path:
    endpoint: dict[str, Any] = {
        "name": "candidate",
        "provider": "openai-compatible",
        "base_url": "https://candidate.example.test/v1",
        "model": "synthetic-model",
    }
    if api_key_env is not None:
        endpoint["api_key_env"] = api_key_env
    if price is not None:
        endpoint["price_per_1k_input"] = price
        endpoint["price_per_1k_output"] = 0.0
    document: dict[str, Any] = {
        "version": 1,
        "defaults": {"concurrency": 1, "timeout_s": 10},
        "endpoints": [endpoint],
        "cases": [
            {
                "id": "basic",
                "description": "基础用例",
                "tags": ["smoke"],
                "input": {"messages": [{"role": "user", "content": "basic"}]},
                "assert": {"type": "exact", "value": "OK"},
            },
            {
                "id": "detail",
                "description": "多断言用例",
                "tags": ["detail"],
                "weight": 2,
                "input": {"messages": [{"role": "user", "content": "detail"}]},
                "assert": [
                    {"type": "contains", "value": "OK"},
                    {"type": "not_regex", "value": "BAD"},
                ],
            },
        ],
    }
    path.write_text(
        yaml.safe_dump(document, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )
    return path


def install_http(
    monkeypatch: pytest.MonkeyPatch,
    state: dict[str, Any],
    *,
    status: int = 200,
) -> None:
    def respond(request: httpx.Request) -> httpx.Response:
        if status != 200:
            return httpx.Response(status, text="synthetic failure")
        payload = json.loads(request.content)
        user_text = str(payload["messages"][-1]["content"])
        if state.get("mode") == "fail":
            reply = "BAD"
        else:
            reply = "OK" if user_text == "basic" else "OK-FINE"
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


def test_gui_runtime_helpers(
    tmp_path: Path, tk_root: tk.Tk, monkeypatch: pytest.MonkeyPatch
) -> None:
    class FakeTk:
        def __init__(self) -> None:
            self.withdrawn = False
            self.destroyed = False
            self.tk = SimpleNamespace(call=lambda *_args: "8.6.12")

        def withdraw(self) -> None:
            self.withdrawn = True

        def destroy(self) -> None:
            self.destroyed = True

    fake_root = FakeTk()
    checked: list[object] = []
    monkeypatch.setattr(gui, "ensure_gui_font_support", checked.append)
    monkeypatch.setattr(gui.tk, "Tk", lambda: fake_root)
    assert gui.gui_runtime_check() == "8.6.12"
    assert checked == [fake_root]
    assert fake_root.withdrawn and fake_root.destroyed

    def missing(_name: str) -> str:
        raise PackageNotFoundError("promptbarrier")

    monkeypatch.setattr(gui, "installed_version", missing)
    assert gui._package_version() == "dev"

    missing_icon = tmp_path / "gui.py"
    missing_icon.write_text("", encoding="utf-8")
    monkeypatch.setattr(gui, "__file__", str(missing_icon))
    assert gui._set_window_icon(tk_root) is None

    invalid_icon = tmp_path / "assets" / "promptbarrier.png"
    invalid_icon.parent.mkdir()
    invalid_icon.write_text("not a png", encoding="utf-8")
    monkeypatch.setattr(gui, "__file__", str(missing_icon))
    assert gui._set_window_icon(tk_root) is None

    gui._enable_high_dpi()

    future: Future[int] = Future()
    gui._run_work(lambda: 7, future)
    assert future.result() == 7
    failed: Future[int] = Future()
    gui._run_work(lambda: (_ for _ in ()).throw(RuntimeError("work failed")), failed)
    with pytest.raises(RuntimeError, match="work failed"):
        failed.result()


def test_gui_workflow_filters_export_and_baseline(
    tmp_path: Path, tk_root: tk.Tk, monkeypatch: pytest.MonkeyPatch
) -> None:
    config_path = write_gate(tmp_path / "gate.yaml")
    state: dict[str, Any] = {"mode": "pass"}
    install_http(monkeypatch, state)
    dialogs = Dialogs()
    dialogs.install(monkeypatch)

    app = gui.PromptBarrierApp(tk_root, config_path=config_path)
    tk_root.update()
    assert "配置已加载" in app.status_var.get()
    assert tuple(app.endpoint_combo.cget("values")) == (gui.ALL_ENDPOINTS, "candidate")
    assert tuple(app.tag_combo.cget("values")) == (gui.ALL_TAGS, "detail", "smoke")
    assert app.export_button.instate(["disabled"])

    app.run_evaluation()
    wait_for(
        tk_root,
        lambda: not app._busy and app.gate is not None and app.gate.exit_code == 0,
    )
    assert app.dashboard_cards["gate"].cget("text") == "通过"
    assert app.dashboard_cards["pass_rate"].cget("text") == "100.00%"
    assert app.dashboard_cards["latency"].cget("text") != "—"
    assert app.dashboard_cards["cost"].cget("text") == "$0.00002"
    assert app.summary_var.get() == "通过 2 · 不稳定 0 · 失败 0 · 错误 0"
    assert app.issue_tree.item("issue-placeholder", "values")[0] == "信息"
    assert len(app.case_tree.get_children()) == 2
    assert app.export_button.instate(["!disabled"])

    detail_iid = next(iid for iid, row in app.rows.items() if row.case_id == "detail")
    app.case_tree.selection_set(detail_iid)
    app._on_case_select()
    assert app.detail_title_var.get() == "detail · 通过"
    assert app.assertion_tree.get_children() == ("assertion-0", "assertion-1")
    assert app.assertion_tree.item("assertion-1", "values")[2] == "通过"
    assert "本次运行没有可用的基线" in app.baseline_text.get("1.0", "end-1c")
    assert app.dashboard_notes["pass_rate"].cget("text") == "无基线对比"

    app.case_tree.selection_remove(detail_iid)
    app._on_case_select()
    assert app.detail_title_var.get() == "请选择一条用例"
    assert app.assertion_tree.get_children() == ()
    assert app.baseline_text.get("1.0", "end-1c") == "—"

    app.tag_var.set("detail")
    app.run_evaluation()
    wait_for(
        tk_root,
        lambda: not app._busy and app.gate is not None and len(app.results) == 1,
    )
    assert app.rows["case-0"].case_id == "detail"
    app.tag_var.set(gui.ALL_TAGS)
    app.endpoint_var.set("candidate")
    app.run_evaluation()
    wait_for(
        tk_root,
        lambda: not app._busy and app.gate is not None and len(app.results) == 2,
    )
    assert app.dashboard_endpoint_var.get() == "展示端点：candidate"
    app.endpoint_var.set(gui.ALL_ENDPOINTS)

    dialogs.reason = "  GUI 基线  "
    app._update_baseline()
    wait_for(
        tk_root,
        lambda: (
            not app._busy
            and (tmp_path / "gate.baseline.json").is_file()
            and app.gate is not None
            and app.gate.exit_code == 0
        ),
    )
    baseline_document = json.loads((tmp_path / "gate.baseline.json").read_text(encoding="utf-8"))
    assert baseline_document["reason"] == "GUI 基线"
    assert any("基线已更新" in item for item in dialogs.infos)
    assert "基线已更新" in app.status_var.get()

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
    assert app.dashboard_notes["pass_rate"].cget("text") != "无基线对比"
    app.case_tree.selection_set(detail_iid)
    app._on_case_select()
    baseline_view = app.baseline_text.get("1.0", "end-1c")
    assert "基线：通过" in baseline_view
    assert "当前：通过" in baseline_view
    assert "回复指纹：未变化" in baseline_view
    assert "费用差：+$0" in baseline_view

    state["mode"] = "fail"
    app.run_evaluation()
    wait_for(
        tk_root,
        lambda: not app._busy and app.gate is not None and app.gate.exit_code == 1,
    )
    assert app.dashboard_cards["gate"].cget("text") == "阻断"
    app.case_tree.selection_set(detail_iid)
    app._on_case_select()
    assert app.assertion_tree.item("assertion-1", "values")[2] == "失败"
    baseline_view = app.baseline_text.get("1.0", "end-1c")
    assert "基线：通过" in baseline_view
    assert "当前：失败" in baseline_view
    assert "回复指纹：已变化" in baseline_view

    for label, suffix in (
        ("Markdown", ".md"),
        ("HTML", ".html"),
        ("JSON", ".json"),
        ("JUnit", ".xml"),
    ):
        target = tmp_path / f"report{suffix}"
        dialogs.save_path = str(target)
        app.export_format_var.set(label)
        app._export_report()
        assert target.is_file()
        assert f"已导出 {label} 报告" in app.status_var.get()
        assert "BAD" not in target.read_text(encoding="utf-8")
    html = (tmp_path / "report.html").read_text(encoding="utf-8")
    assert "门禁退出码 1" in html and "回复指纹已变化" in html
    assert any("导出完成" in item for item in dialogs.infos)

    dialogs.save_path = ""
    app._export_report()
    dialogs.save_path = str(tmp_path)
    app._export_report()
    assert any("导出失败" in item for item in dialogs.errors)

    saved_controller = app.controller
    app.controller = GuiController(config_path)
    dialogs.save_path = str(tmp_path / "report-error.md")
    app._export_report()
    assert any("请先运行评测" in item for item in dialogs.errors)
    app.controller = saved_controller

    app.export_format_var.set("Unknown")
    fallback = tmp_path / "fallback.md"
    dialogs.save_path = str(fallback)
    app._export_report()
    assert "## promptbarrier 评测报告" in fallback.read_text(encoding="utf-8")

    dialogs.reason = None
    app._update_baseline()
    dialogs.reason = "   "
    app._update_baseline()
    assert any("缺少原因" in item for item in dialogs.warnings)

    state["mode"] = "pass"
    app.run_evaluation()
    wait_for(
        tk_root,
        lambda: not app._busy and app.gate is not None and app.gate.exit_code == 0,
    )
    app._render_run(app.settings, app.results, GateResult(exit_code=1))
    assert app.issue_tree.item("issue-placeholder", "values")[0] == "阻断"

    dialogs.open_path = str(config_path)
    app._choose_config()
    assert app.config_var.get() == str(config_path)
    assert "配置已加载" in app.status_var.get()

    dialogs.open_path = ""
    app._choose_config()

    app.config_var.set(str(config_path))
    dialogs.open_path = str(config_path)
    app._choose_config()
    assert app._metadata_after_id is None

    invalid_path = tmp_path / "invalid.yaml"
    invalid_path.write_text("version: [\n", encoding="utf-8")
    dialogs.open_path = str(invalid_path)
    app._choose_config()
    assert app.api_key_var.get() == "配置无效"
    assert any("配置错误" in item for item in dialogs.errors)

    app.config_var.set("")
    app._refresh_config_metadata()
    assert app.api_key_var.get() == "未加载配置"
    app._refresh_config_metadata(show_error=True)
    assert app.api_key_var.get() == "未加载配置"

    app.config_var.set(str(config_path))
    app._refresh_config_metadata()
    app._update_choices(None)
    assert tuple(app.endpoint_combo.cget("values")) == (gui.ALL_ENDPOINTS,)
    assert tuple(app.tag_combo.cget("values")) == (gui.ALL_TAGS,)
    app._update_api_key_status(None)
    assert app.api_key_var.get() == "未加载配置"

    app._close()
    app._close()


def test_gui_error_paths_missing_key_and_shutdown(
    tmp_path: Path, tk_root: tk.Tk, monkeypatch: pytest.MonkeyPatch
) -> None:
    config_path = write_gate(tmp_path / "gate.yaml")
    install_http(monkeypatch, {"mode": "pass"})
    dialogs = Dialogs()
    dialogs.install(monkeypatch)

    app = gui.PromptBarrierApp(tk_root, config_path=tmp_path / "missing.yaml")
    tk_root.update()
    assert "请选择" in app.status_var.get()
    app.config_var.set("")
    app.run_evaluation()
    app._update_baseline()
    app._export_report()
    assert len(dialogs.warnings) == 3

    app.config_var.set(str(config_path))
    app._refresh_config_metadata(show_error=False)
    assert app.settings is not None

    app._busy = True
    app.run_evaluation()
    app._update_baseline()
    app._export_report()
    app._choose_config()
    app._start_work(lambda: 1, lambda _result: None, "status", "title")
    app._set_busy(False)

    app._start_work(
        lambda: (_ for _ in ()).throw(RuntimeError("worker boom")),
        lambda _result: None,
        "正在处理",
        "处理失败",
    )
    wait_for(tk_root, lambda: not app._busy)
    assert "处理失败：worker boom" in app.status_var.get()
    assert any("处理失败" in item for item in dialogs.errors)

    class BrokenThread:
        def __init__(self, **_kwargs: object) -> None:
            raise RuntimeError("thread unavailable")

    with monkeypatch.context() as context:
        context.setattr(gui, "Thread", BrokenThread)
        app._start_work(lambda: 1, lambda _result: None, "正在处理", "线程失败")
    wait_for(tk_root, lambda: not app._busy)
    assert any("线程失败" in item for item in dialogs.errors)

    pending: Future[int] = Future()
    app._closed = True
    app._poll_work(pending, lambda _result: None, "ignored")
    assert app._poll_id is None
    app._closed = False

    missing_key_config = write_gate(
        tmp_path / "missing-key.yaml",
        api_key_env="PROMPTBARRIER_GUI_MISSING_KEY_FOR_TEST",
    )
    monkeypatch.delenv("PROMPTBARRIER_GUI_MISSING_KEY_FOR_TEST", raising=False)
    app.config_var.set(str(missing_key_config))
    app._refresh_config_metadata()
    assert "未设置" in app.api_key_var.get()
    dialogs.reason = "不应写入"
    app._update_baseline()
    wait_for(
        tk_root,
        lambda: not app._busy and app.gate is not None and app.gate.exit_code == 2,
    )
    assert not (tmp_path / "missing-key.baseline.json").exists()
    assert any("基线未写入" in item for item in dialogs.warnings)
    assert app.status_var.get() == "评测存在执行错误，基线未写入。"
    assert app.issue_tree.item("issue-placeholder", "values")[0] == "错误"

    install_http(monkeypatch, {"mode": "pass"}, status=403)
    app.config_var.set(str(config_path))
    app._refresh_config_metadata()
    app.run_evaluation()
    wait_for(
        tk_root,
        lambda: not app._busy and app.gate is not None and app.gate.exit_code == 3,
    )
    assert app.issue_tree.item("issue-placeholder", "values")[0] == "错误"

    app._metadata_after_id = tk_root.after(1000, lambda: None)
    app._poll_id = tk_root.after(1000, lambda: None)
    app._close()
    app._close()


def test_run_gui_enters_and_leaves_event_loop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    try:
        gui.gui_runtime_check()
    except (tk.TclError, RuntimeError) as exc:
        pytest.skip(f"Tk display unavailable: {exc}")

    config_path = write_gate(tmp_path / "gate.yaml")
    original_tk = tk.Tk

    class ClosingTk(original_tk):
        def __init__(self) -> None:
            super().__init__()
            self.withdraw()
            self.after(30, self.destroy)

    monkeypatch.setattr(gui.tk, "Tk", ClosingTk)
    assert gui.run_gui(config_path) == 0


def test_desktop_self_test_end_to_end() -> None:
    try:
        gui.gui_runtime_check()
    except (tk.TclError, RuntimeError) as exc:
        pytest.skip(f"Tk display unavailable: {exc}")

    from promptbarrier.desktop_selftest import run_gui_self_test

    run_gui_self_test()


def test_desktop_entry_point_helpers(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setattr(desktop.sys, "platform", "linux")
    desktop._show_message_box("message")

    monkeypatch.setattr(desktop.sys, "platform", "win32")
    shown: list[tuple[object, ...]] = []
    fake_user32 = SimpleNamespace(MessageBoxW=lambda *_args: shown.append(_args))
    fake_windll = SimpleNamespace(user32=fake_user32)
    monkeypatch.setattr(desktop.ctypes, "windll", fake_windll, raising=False)
    desktop._show_message_box("message")
    assert len(shown) == 1

    assert desktop._show_startup_error(RuntimeError("boom"), check_runtime=False) == 2
    assert len(shown) == 2
    output = capsys.readouterr()
    assert "boom" in output.err
    log = tmp_path / "local" / "promptbarrier" / "startup-error.log"
    assert "boom" in log.read_text(encoding="utf-8")


def test_gui_layout_guide_language_focus_and_empty_state(
    tmp_path: Path, tk_root: tk.Tk, monkeypatch: pytest.MonkeyPatch
) -> None:
    config_path = write_gate(tmp_path / "gate.yaml")
    install_http(monkeypatch, {"mode": "pass"})
    dialogs = Dialogs()
    dialogs.install(monkeypatch)
    app = gui.PromptBarrierApp(tk_root, config_path=config_path)
    tk_root.update()

    assert app._guide_visible and app.guide_frame.winfo_manager() == "grid"
    assert app._empty_visible and app.empty_state_label.winfo_manager() == "grid"
    assert app.empty_state_var.get().startswith("尚未运行评测")
    assert app.run_button.instate(["!disabled"])
    assert app.export_button.instate(["disabled"])
    assert app.update_baseline_button.instate(["!disabled"])
    for widget in (
        app.config_entry,
        app.choose_button,
        app.new_project_button,
        app.validate_button,
        app.run_button,
        app.demo_button,
        app.update_baseline_button,
        app.export_button,
        app.endpoint_combo,
        app.tag_combo,
        app.export_format_combo,
        app.case_tree,
        app.assertion_tree,
        app.issue_tree,
    ):
        assert str(widget.cget("takefocus")).lower() in {"1", "true"}
    for sequence in (
        "<F5>",
        "<Control-Return>",
        "<Control-o>",
        "<Control-n>",
        "<Control-e>",
        "<Escape>",
    ):
        assert tk_root.bind(sequence)

    app.language_var.set("English")
    tk_root.update()
    assert app.language == "en"
    assert app.header_title.cget("text") == "PromptBarrier · Prompt regression gate"
    assert app.run_button.cget("text") == "Run gate  F5"
    assert app.new_project_button.cget("text") == "New project…"
    assert app.case_tree.heading("case", "text") == "Case"
    assert app.issue_tree.heading("message", "text") == "Message"
    assert tuple(app.endpoint_combo.cget("values")) == (gui.ALL_ENDPOINTS_EN, "candidate")
    assert app.empty_state_var.get().startswith("No evaluation yet")
    assert app.guide_title_var.get() == "Getting started"
    app.language_var.set("中文")
    tk_root.update()
    assert app.language == "zh"
    assert app.header_title.cget("text") == "PromptBarrier · 提示词回归门禁"
    assert app.run_button.cget("text") == "运行评测  F5"
    assert app.case_tree.heading("case", "text") == "用例"
    assert tuple(app.endpoint_combo.cget("values")) == (gui.ALL_ENDPOINTS, "candidate")

    app.run_evaluation()
    wait_for(
        tk_root,
        lambda: not app._busy and app.gate is not None and app.gate.exit_code == 0,
    )
    assert not app._guide_visible and app.guide_frame.winfo_manager() == ""
    assert not app._empty_visible and app.empty_state_label.winfo_manager() == ""
    assert app.export_button.instate(["!disabled"])
    app._close()


def test_gui_error_feedback_and_diagnostic_jump(
    tmp_path: Path, tk_root: tk.Tk, monkeypatch: pytest.MonkeyPatch
) -> None:
    from promptbarrier.gui_theme import TOKENS

    dialogs = Dialogs()
    dialogs.install(monkeypatch)
    app = gui.PromptBarrierApp(tk_root, config_path=tmp_path / "missing.yaml")
    tk_root.update()
    assert app.run_button.instate(["disabled"])
    assert app.validate_button.instate(["disabled"])
    assert app.update_baseline_button.instate(["disabled"])
    assert app.export_button.instate(["disabled"])

    invalid = tmp_path / "invalid.yaml"
    invalid.write_text("version: [\n", encoding="utf-8")
    dialogs.open_path = str(invalid)
    app._choose_config()
    tk_root.update()
    assert app.notice_var.get().startswith("配置错误")
    assert str(app.notice_label.cget("foreground")) == TOKENS.fail_color
    assert app.run_button.instate(["disabled"])
    assert any("配置错误" in item for item in dialogs.errors)

    config_path = write_gate(tmp_path / "gate.yaml")
    document = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    document["thresholds"] = {"fail_on_critical_tag": True}
    document["cases"][1]["tags"] = ["detail", "critical"]
    config_path.write_text(
        yaml.safe_dump(document, allow_unicode=True, sort_keys=False), encoding="utf-8"
    )
    install_http(monkeypatch, {"mode": "fail"})
    dialogs.open_path = str(config_path)
    app._choose_config()
    tk_root.update()
    assert app.settings is not None
    assert app.run_button.instate(["!disabled"])
    assert app.update_baseline_button.instate(["!disabled"])

    app.run_evaluation()
    wait_for(
        tk_root,
        lambda: not app._busy and app.gate is not None and app.gate.exit_code == 1,
    )
    issue_iid = next(
        iid for iid, row in app.issue_rows.items() if row is not None and row.case_id == "detail"
    )
    target_iid = next(iid for iid, row in app.rows.items() if row.case_id == "detail")
    app.issue_tree.selection_set(issue_iid)
    app._on_issue_activate()
    assert app.case_tree.selection() == (target_iid,)
    assert app.assertion_tree.selection()
    assert "已定位到用例 detail" in app.notice_var.get()
    app._close()


def test_gui_cancel_long_running_work(
    tmp_path: Path, tk_root: tk.Tk, monkeypatch: pytest.MonkeyPatch
) -> None:
    from threading import Event

    config_path = write_gate(tmp_path / "gate.yaml")
    dialogs = Dialogs()
    dialogs.install(monkeypatch)
    app = gui.PromptBarrierApp(tk_root, config_path=config_path)
    tk_root.update()

    started = Event()
    release = Event()
    completed: list[int] = []

    def slow_work() -> int:
        started.set()
        release.wait(5)
        return 99

    app._start_work(slow_work, completed.append, "正在处理…", "处理失败")
    wait_for(tk_root, lambda: started.is_set())
    assert app._busy
    assert app.cancel_button.winfo_manager() == "grid"
    assert app.cancel_button.instate(["!disabled"])
    assert app.progress.winfo_manager() == "grid"
    assert app.run_button.instate(["disabled"])
    app._cancel_work()
    assert not app._busy
    assert app.status_var.get() == "已取消当前操作。"
    assert app.cancel_button.winfo_manager() == ""
    assert app.progress.winfo_manager() == ""
    assert app.run_button.instate(["!disabled"])
    release.set()
    wait_for(tk_root, lambda: not app._busy)
    assert completed == []
    app._close()
