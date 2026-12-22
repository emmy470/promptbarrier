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
from threading import Thread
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

    state = {"mode": "pass"}

    class SelftestEndpoint(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            if self.path != "/v1/chat/completions":
                self.send_error(404)
                return
            try:
                request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                user_text = str(request["messages"][-1]["content"])
            except (KeyError, TypeError, ValueError):
                self.send_error(400)
                return
            if state["mode"] == "fail":
                reply = RAW_REPLY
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
            reports = {
                ".md": base / "report.md",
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
            app = gui.PromptBarrierApp(root, config_path=config_path)
            root.update()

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

            for label in ("Markdown", "JSON", "JUnit"):
                app.export_format_var.set(label)
                app._export_report()

            markdown = reports[".md"].read_text(encoding="utf-8")
            if "## promptbarrier 评测报告" not in markdown or "门禁退出码 `1`" not in markdown:
                raise RuntimeError("桌面 Markdown 报告内容不正确")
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
