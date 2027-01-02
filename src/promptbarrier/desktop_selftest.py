"""Built-in end-to-end desktop smoke test for packaged applications."""

from __future__ import annotations

import contextlib
import json
import os
import tempfile
import tkinter as tk
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Event, Thread
from time import monotonic, sleep
from tkinter import filedialog, messagebox, simpledialog, ttk
from typing import Any
from xml.etree.ElementTree import fromstring

import yaml

from promptbarrier import gui

RAW_REPLY = "SELFTEST-RAW-FORBIDDEN-9f3a"


def _wait_for(
    root: tk.Tk,
    condition: Callable[[], bool],
    label: str,
    timeout: float = 20.0,
) -> None:
    deadline = monotonic() + timeout
    while not condition() and monotonic() < deadline:
        root.update()
        sleep(0.01)
    if not condition():
        raise RuntimeError(f"桌面自检超时：{label}")


def _collect_text(app: gui.PromptBarrierApp) -> str:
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

    def walk(widget: tk.Misc) -> None:
        if isinstance(widget, tk.Text):
            parts.append(widget.get("1.0", "end-1c"))
        elif isinstance(widget, ttk.Treeview):
            for item in widget.get_children():
                parts.extend(str(value) for value in widget.item(item, "values"))
        else:
            try:
                text = widget.cget("text")
            except tk.TclError:
                text = ""
            if text:
                parts.append(str(text))
        for child in widget.winfo_children():
            walk(child)

    walk(app.root)
    return "\n".join(parts)


def run_gui_self_test() -> None:
    """Exercise real Tk controls, a loopback endpoint, baseline update, and export."""

    state: dict[str, Any] = {"mode": "pass", "requests": 0}

    class SelftestEndpoint(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            if self.path != "/v1/chat/completions":
                self.send_error(404)
                return
            state["requests"] = int(state["requests"]) + 1
            try:
                request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                user_text = str(request["messages"][-1]["content"])
            except (KeyError, TypeError, ValueError):
                self.send_error(400)
                return
            if state["mode"] == "fail":
                reply = RAW_REPLY
            elif user_text == "项目自检 PROJ-42":
                reply = "PROJECT-OK"
            elif user_text == "basic":
                reply = "SELFTEST-OK"
            else:
                reply = "SELFTEST-OK"
            body = json.dumps(
                {
                    "choices": [{"message": {"content": reply}}],
                    "usage": {"prompt_tokens": 12, "completion_tokens": 4},
                }
            ).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args: object) -> None:
            pass

    previous_no_proxy = os.environ.get("NO_PROXY")
    previous_no_proxy_lower = os.environ.get("no_proxy")
    os.environ["NO_PROXY"] = "127.0.0.1,localhost"
    os.environ["no_proxy"] = "127.0.0.1,localhost"

    original_open = filedialog.askopenfilename
    original_save = filedialog.asksaveasfilename
    original_askstring = simpledialog.askstring
    original_info = messagebox.showinfo
    original_warning = messagebox.showwarning
    original_error = messagebox.showerror
    errors: list[str] = []
    server: ThreadingHTTPServer | None = None
    server_thread: Thread | None = None
    root: tk.Tk | None = None

    try:
        with tempfile.TemporaryDirectory(prefix="promptbarrier-selftest-") as temp:
            base = Path(temp)
            config_path = base / "gate.yaml"
            baseline_path = base / "gate.baseline.json"
            project_dir = base / "new-project"
            project_dir.mkdir()
            project_prompt = (project_dir / "project-prompt.md").resolve()
            project_prompt.write_text("项目自检 {{ ticket_id }}", encoding="utf-8")
            project_config = (project_dir / "gate.yaml").resolve()
            project_baseline = (project_dir / "gate.baseline.json").resolve()
            reports = {
                ".md": base / "report.md",
                ".html": base / "report.html",
                ".json": base / "report.json",
                ".xml": base / "report.xml",
            }

            server = ThreadingHTTPServer(("127.0.0.1", 0), SelftestEndpoint)
            document: dict[str, Any] = {
                "version": 1,
                "defaults": {"concurrency": 1, "timeout_s": 10},
                "endpoints": [
                    {
                        "name": "selftest",
                        "provider": "openai-compatible",
                        "base_url": f"http://127.0.0.1:{server.server_port}/v1",
                        "model": "selftest-model",
                        "price_per_1k_input": 0.001,
                        "price_per_1k_output": 0.002,
                    }
                ],
                "cases": [
                    {
                        "id": "selftest-basic",
                        "description": "基础通过用例",
                        "tags": ["selftest"],
                        "input": {"messages": [{"role": "user", "content": "basic"}]},
                        "assert": {"type": "exact", "value": "SELFTEST-OK"},
                    },
                    {
                        "id": "selftest-detail",
                        "description": "多断言详情用例",
                        "tags": ["selftest", "detail"],
                        "input": {"messages": [{"role": "user", "content": "detail"}]},
                        "assert": [
                            {"type": "contains", "value": "SELFTEST"},
                            {"type": "not_regex", "value": "FORBIDDEN"},
                        ],
                    },
                ],
                "thresholds": {"min_pass_rate": 1.0, "fail_on_critical_tag": False},
            }
            config_path.write_text(
                yaml.safe_dump(document, allow_unicode=True, sort_keys=False),
                encoding="utf-8",
            )
            server_thread = Thread(target=server.serve_forever, daemon=True)
            server_thread.start()

            def open_dialog(**_kwargs: object) -> str:
                return str(config_path)

            def save_dialog(**kwargs: object) -> str:
                extension = str(kwargs.get("defaultextension", ".md"))
                return str(reports.get(extension, base / "report.txt"))

            def ask_reason(*_args: object, **_kwargs: object) -> str:
                return "桌面发布自检"

            def show_info(*_args: object, **_kwargs: object) -> str:
                return "ok"

            def record_error(*args: object, **_kwargs: object) -> str:
                errors.append(": ".join(str(arg) for arg in args))
                return "ok"

            filedialog.askopenfilename = open_dialog
            filedialog.asksaveasfilename = save_dialog
            simpledialog.askstring = ask_reason
            messagebox.showinfo = show_info
            messagebox.showwarning = record_error
            messagebox.showerror = record_error

            root = tk.Tk()
            root.withdraw()
            gui.ensure_gui_font_support(root)
            app = gui.PromptBarrierApp(root, config_path=config_path)
            root.update()
            if not app._guide_visible or not app._empty_visible:
                raise RuntimeError("桌面首次引导或空状态未显示")
            if app.cancel_button.winfo_manager() != "":
                raise RuntimeError("空闲时取消按钮不应显示")
            app.language_var.set("English")
            root.update()
            if app.header_title.cget("text") != "PromptBarrier · Prompt regression gate":
                raise RuntimeError("桌面英文切换未更新标题")
            if app.run_button.cget("text") != "Run gate  F5":
                raise RuntimeError("桌面英文切换未更新操作按钮")
            if app.case_tree.heading("case", "text") != "Case":
                raise RuntimeError("桌面英文切换未更新表头")
            app.language_var.set("中文")
            root.update()
            if app.header_title.cget("text") != "PromptBarrier · 提示词回归门禁":
                raise RuntimeError("桌面中文切换未恢复标题")

            cancel_release = Event()
            cancelled_results: list[int] = []

            def cancellable_work() -> int:
                cancel_release.wait(5)
                return 7

            app._start_work(cancellable_work, cancelled_results.append, "正在等待…", "等待失败")
            root.update()
            if not app._busy or app.cancel_button.winfo_manager() != "grid":
                raise RuntimeError("运行中未显示取消按钮")
            app._cancel_work()
            if app._busy or app.status_var.get() != "已取消当前操作。":
                raise RuntimeError("取消操作未结束当前任务")
            cancel_release.set()
            root.update()
            sleep(0.05)
            root.update()
            if cancelled_results:
                raise RuntimeError("已取消任务仍回调了结果")
            if app._guide_visible is not True:
                raise RuntimeError("取消后未恢复首次引导")

            app._run_demo()
            _wait_for(
                root,
                lambda: not app._busy and app.demo_run is not None,
                "内置演示",
            )
            demo = app.demo_run
            if demo is None or demo.exit_codes != (0, 1, 0):
                raise RuntimeError("桌面内置演示退出码不是 0 → 1 → 0")
            if app.status_var.get() != ("示例：正常 4/4 通过 → 邮箱泄露 3/4 阻断 → 恢复 4/4 通过"):
                raise RuntimeError("桌面内置演示状态摘要不正确")
            if not app._demo_mode or not app.update_baseline_button.instate(["disabled"]):
                raise RuntimeError("桌面内置演示未隔离基线操作")
            demo_issues = [
                app.issue_tree.item(item, "values") for item in app.issue_tree.get_children()
            ]
            if not any(
                values[1] == "fail_on_critical_tag" and "invoice-resend" in values[2]
                for values in demo_issues
            ):
                raise RuntimeError("桌面内置演示缺少 invoice-resend 阻断诊断")
            if "invoice@example.invalid" in _collect_text(app):
                raise RuntimeError("桌面内置演示泄露了合成邮箱")

            app._choose_config()
            if app._demo_mode or app.demo_run is not None:
                raise RuntimeError("切换到现有配置后未退出示例模式")

            requests_before_validation = int(state["requests"])
            app._validate_config()
            _wait_for(
                root,
                lambda: not app._busy and app.issue_title_var.get().startswith("配置检查"),
                "离线配置检查",
            )
            if int(state["requests"]) != requests_before_validation:
                raise RuntimeError("离线配置检查发起了模型请求")
            if baseline_path.exists():
                raise RuntimeError("离线配置检查写入了基线")
            validation_values = [
                app.issue_tree.item(item, "values") for item in app.issue_tree.get_children()
            ]
            if not any(values[1] == "baseline_missing" for values in validation_values):
                raise RuntimeError("离线配置检查未报告缺少基线告警")

            app._new_project()
            dialog = app.project_dialog
            if dialog is None:
                raise RuntimeError("未打开新建评测项目对话框")
            if not dialog.submit_button.instate(["disabled"]):
                raise RuntimeError("新建项目空表单应禁用创建按钮")
            dialog.prompt_var.set(str(project_prompt))
            dialog.detect_button.invoke()
            if dialog.variables != ("ticket_id",):
                raise RuntimeError("新建项目未识别简单变量")
            if dialog.output_var.get() != str(project_config):
                raise RuntimeError("新建项目未自动建议同目录配置路径")
            dialog.variable_vars["ticket_id"].set("PROJ-42")
            dialog.base_url_var.set(f"http://127.0.0.1:{server.server_port}/v1")
            dialog.model_var.set("selftest-model")
            dialog.expected_var.set("PROJECT-OK")
            if dialog.submit_button.instate(["disabled"]):
                raise RuntimeError("新建项目填写完整后应启用创建按钮")
            dialog.submit_button.invoke()
            if not project_config.is_file():
                raise RuntimeError("新建项目未生成 gate.yaml")
            if app.config_var.get() != str(project_config):
                raise RuntimeError("新建项目未自动载入主窗口")
            if app.settings is None or "local" not in tuple(app.endpoint_combo.cget("values")):
                raise RuntimeError("新建项目后端点选项未刷新")

            app.run_evaluation()
            _wait_for(
                root,
                lambda: not app._busy and app.gate is not None and app.gate.exit_code == 0,
                "新建项目首次评测",
            )
            app._update_baseline()
            _wait_for(
                root,
                lambda: not app._busy and project_baseline.is_file() and app.gate is not None,
                "新建项目更新基线",
            )
            app.run_evaluation()
            _wait_for(
                root,
                lambda: (
                    not app._busy
                    and app.gate is not None
                    and app.gate.exit_code == 0
                    and app.gate.comparison is not None
                ),
                "新建项目基线复跑",
            )

            app._choose_config()
            if app.settings is None or len(app.settings.cases) != 2:
                raise RuntimeError("未切换回原始自检配置")

            app.run_evaluation()
            _wait_for(
                root,
                lambda: not app._busy and app.gate is not None,
                "首次评测",
            )
            if app.gate is None or app.gate.exit_code != 0:
                raise RuntimeError("桌面自检首次评测未通过")
            if app.dashboard_cards["gate"].cget("text") != "通过":
                raise RuntimeError("桌面门禁卡片未显示通过")
            if app.dashboard_cards["pass_rate"].cget("text") != "100.00%":
                raise RuntimeError("桌面通过率卡片不正确")
            if app.dashboard_cards["latency"].cget("text") == "—":
                raise RuntimeError("桌面延迟卡片为空")
            if app.dashboard_cards["cost"].cget("text") == "—":
                raise RuntimeError("桌面费用卡片为空")

            app._update_baseline()
            _wait_for(
                root,
                lambda: not app._busy and baseline_path.is_file(),
                "更新基线",
            )
            baseline_document = json.loads(baseline_path.read_text(encoding="utf-8"))
            if baseline_document.get("reason") != "桌面发布自检":
                raise RuntimeError("桌面基线未记录更新原因")
            if app.gate is None or app.gate.exit_code != 0:
                raise RuntimeError("桌面更新基线后门禁未通过")

            app.run_evaluation()
            _wait_for(
                root,
                lambda: (
                    not app._busy
                    and app.gate is not None
                    and app.gate.exit_code == 0
                    and not app.gate.issues
                ),
                "基线更新后复评",
            )

            state["mode"] = "fail"
            app.run_evaluation()
            _wait_for(
                root,
                lambda: not app._busy and app.gate is not None and app.gate.exit_code == 1,
                "失败场景评测",
            )
            if app.dashboard_cards["gate"].cget("text") != "阻断":
                raise RuntimeError("桌面失败场景未显示阻断")
            detail_iid = next(
                (iid for iid, row in app.rows.items() if row.case_id == "selftest-detail"),
                None,
            )
            if detail_iid is None:
                raise RuntimeError("桌面用例列表缺少详情用例")
            app.case_tree.selection_set(detail_iid)
            app._on_case_select()
            assertion_items = app.assertion_tree.get_children()
            if len(assertion_items) != 2:
                raise RuntimeError("桌面断言明细数量不正确")
            second_values = app.assertion_tree.item(assertion_items[1], "values")
            if second_values[2] != "失败":
                raise RuntimeError("桌面断言明细未显示失败")
            baseline_view = app.baseline_text.get("1.0", "end-1c")
            for expected in ("基线：通过", "当前：失败", "回复指纹：已变化"):
                if expected not in baseline_view:
                    raise RuntimeError(f"桌面基线对比缺少：{expected}")
            if RAW_REPLY in _collect_text(app):
                raise RuntimeError("桌面界面显示了原始模型回复")

            for label in ("Markdown", "HTML", "JSON", "JUnit"):
                app.export_format_var.set(label)
                app._export_report()

            markdown = reports[".md"].read_text(encoding="utf-8")
            if "## promptbarrier 评测报告" not in markdown or "门禁退出码 `1`" not in markdown:
                raise RuntimeError("桌面 Markdown 报告内容不正确")
            html = reports[".html"].read_text(encoding="utf-8")
            if "门禁阻断" not in html or "selftest-detail" not in html or "<style>" not in html:
                raise RuntimeError("桌面 HTML 报告内容不正确")
            json_report = json.loads(reports[".json"].read_text(encoding="utf-8"))
            if json_report["gate"]["exit_code"] != 1:
                raise RuntimeError("桌面 JSON 报告门禁退出码不正确")
            junit = fromstring(reports[".xml"].read_text(encoding="utf-8"))
            exit_property = junit.find("properties/property[@name='promptbarrier.exit_code']")
            if exit_property is None or exit_property.get("value") != "1":
                raise RuntimeError("桌面 JUnit 报告门禁退出码不正确")
            for report_path in reports.values():
                if RAW_REPLY in report_path.read_text(encoding="utf-8"):
                    raise RuntimeError("桌面导出的报告包含原始模型回复")

            state["mode"] = "pass"
            app.run_evaluation()
            _wait_for(
                root,
                lambda: not app._busy and app.gate is not None and app.gate.exit_code == 0,
                "恢复通过场景",
            )
            if errors:
                raise RuntimeError("；".join(errors))
    finally:
        filedialog.askopenfilename = original_open
        filedialog.asksaveasfilename = original_save
        simpledialog.askstring = original_askstring
        messagebox.showinfo = original_info
        messagebox.showwarning = original_warning
        messagebox.showerror = original_error
        if root is not None:
            with contextlib.suppress(Exception):
                root.destroy()
        if server is not None:
            server.shutdown()
            server.server_close()
        if server_thread is not None:
            server_thread.join(timeout=5)
        if previous_no_proxy is None:
            os.environ.pop("NO_PROXY", None)
        else:
            os.environ["NO_PROXY"] = previous_no_proxy
        if previous_no_proxy_lower is None:
            os.environ.pop("no_proxy", None)
        else:
            os.environ["no_proxy"] = previous_no_proxy_lower
