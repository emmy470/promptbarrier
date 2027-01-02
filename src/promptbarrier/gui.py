"""Tkinter desktop workbench for PromptBarrier."""

from __future__ import annotations

import contextlib
import ctypes
import sys
import tkinter as tk
from collections.abc import Callable, Sequence
from concurrent.futures import Future
from functools import partial
from importlib.metadata import PackageNotFoundError
from importlib.metadata import version as installed_version
from pathlib import Path
from threading import Thread
from time import monotonic
from tkinter import filedialog, messagebox, simpledialog, ttk
from typing import Any, Literal, TypeVar, cast

from promptbarrier.baseline.diff import GateResult
from promptbarrier.config import ConfigError, load_config
from promptbarrier.demo import DemoRun, run_demo
from promptbarrier.files import replace_text
from promptbarrier.gui_dashboard import (
    GATE_STATUS_LABELS,
    NOT_RUN_COLOR,
    STATUS_COLORS,
    DashboardData,
    build_dashboard,
    format_cost,
    format_cost_delta,
    format_latency,
    format_latency_delta,
    format_percent,
    format_percent_delta,
    gate_status_label,
    status_segments,
)
from promptbarrier.gui_model import (
    BaselineUpdateOutcome,
    CaseRow,
    GateIssueRow,
    GuiController,
    GuiRun,
    api_key_statuses,
    build_case_detail,
    build_case_rows,
    build_gate_issues,
    format_api_key_summary,
)
from promptbarrier.gui_project import NewProjectDialog
from promptbarrier.gui_theme import (
    TOKENS,
    GuiTheme,
)
from promptbarrier.gui_theme import (
    ensure_gui_font_support as ensure_gui_font_support,
)
from promptbarrier.models import GateConfig
from promptbarrier.project import CreatedProject
from promptbarrier.report import OutputFormat
from promptbarrier.report.common import single_line
from promptbarrier.runner.evaluation import CaseResult
from promptbarrier.validation import ValidationReport, validate_config

BACKGROUND = TOKENS.bg
SURFACE = TOKENS.surface
TEXT = TOKENS.text
MUTED = TOKENS.muted
BORDER = TOKENS.border
ACCENT = TOKENS.accent
FOCUS = TOKENS.focus
BASELINE_BG = TOKENS.baseline_bg
ALL_ENDPOINTS = "全部端点"
ALL_TAGS = "全部标签"
ALL_ENDPOINTS_EN = "All endpoints"
ALL_TAGS_EN = "All tags"
LANGUAGE_VALUES = ("中文", "English")
EXPORT_FORMATS: dict[str, tuple[OutputFormat, str, str]] = {
    "Markdown": (OutputFormat.MARKDOWN, ".md", "promptbarrier-report.md"),
    "HTML": (OutputFormat.HTML, ".html", "promptbarrier-report.html"),
    "JSON": (OutputFormat.JSON, ".json", "promptbarrier-report.json"),
    "JUnit": (OutputFormat.JUNIT, ".xml", "promptbarrier-report.xml"),
}

_Result = TypeVar("_Result")
_TreeAnchor = Literal["nw", "n", "ne", "w", "center", "e", "sw", "s", "se"]


def _run_work(work: Callable[[], _Result], future: Future[_Result]) -> None:
    try:
        result = work()
    except Exception as exc:
        future.set_exception(exc)
    else:
        future.set_result(result)


def _enable_high_dpi() -> None:
    if sys.platform != "win32":
        return
    with contextlib.suppress(AttributeError, OSError):
        ctypes.windll.shcore.SetProcessDpiAwareness(1)


def _package_version() -> str:
    try:
        return installed_version("promptbarrier")
    except PackageNotFoundError:
        return "dev"


def gui_runtime_check() -> str:
    """Verify that Tk can create a window with system fonts and return Tcl/Tk version."""

    root = tk.Tk()
    root.withdraw()
    try:
        ensure_gui_font_support(root)
        return str(root.tk.call("info", "patchlevel"))
    finally:
        root.destroy()


def _set_window_icon(root: tk.Tk) -> tk.PhotoImage | None:
    """Load the packaged PNG mark when the asset is available."""

    icon_path = Path(__file__).resolve().parent / "assets" / "promptbarrier.png"
    if not icon_path.is_file():
        return None
    try:
        image = tk.PhotoImage(file=str(icon_path))
        root.iconphoto(True, image)
        return image
    except tk.TclError:
        return None


class PromptBarrierApp:
    """Single-window desktop UI for running gates and managing baselines."""

    def __init__(
        self,
        root: tk.Tk,
        *,
        config_path: str | Path = "gate.yaml",
    ) -> None:
        self.root = root
        self._launch_directory = Path.cwd()
        self.theme = GuiTheme(root)
        self._scale = self.theme.scale
        self.language = "zh"
        self.controller = GuiController(self._input_path(config_path))
        self.settings: GateConfig | None = None
        self.results: tuple[CaseResult, ...] = ()
        self.gate: GateResult | None = None
        self.rows: dict[str, CaseRow] = {}
        self.case_results: dict[str, CaseResult] = {}
        self.issue_rows: dict[str, GateIssueRow | None] = {}
        self.dashboard_data: DashboardData | None = None
        self.dashboard_cards: dict[str, ttk.Label] = {}
        self.dashboard_notes: dict[str, ttk.Label] = {}
        self._busy = False
        self._closed = False
        self._demo_mode = False
        self.demo_run: DemoRun | None = None
        self._poll_id: str | None = None
        self._metadata_after_id: str | None = None
        self._setting_config = False
        self._work_token = 0
        self._work_started_at = 0.0
        self._notice_level = "info"
        self._empty_visible = False
        self._guide_visible = False
        self._text_bindings: list[tuple[tk.Misc, str, str]] = []
        self._heading_bindings: list[tuple[ttk.Treeview, str, str, str]] = []
        self._icon_image = _set_window_icon(root)
        self._header_icon: tk.PhotoImage | None = None
        self.project_dialog: NewProjectDialog | None = None

        self.config_var = tk.StringVar(root, value=str(config_path))
        self.endpoint_var = tk.StringVar(root, value=ALL_ENDPOINTS)
        self.tag_var = tk.StringVar(root, value=ALL_TAGS)
        self.export_format_var = tk.StringVar(root, value="Markdown")
        self.language_var = tk.StringVar(root, value=LANGUAGE_VALUES[0])
        self.summary_var = tk.StringVar(root, value="尚未运行评测")
        self.status_var = tk.StringVar(root, value="就绪")
        self.health_var = tk.StringVar(root, value="运行评测后显示通过率与断言统计")
        self.api_key_var = tk.StringVar(root, value="未加载配置")
        self.dashboard_endpoint_var = tk.StringVar(root, value="端点：—")
        self.detail_title_var = tk.StringVar(root, value="请选择一条用例")
        self.detail_summary_var = tk.StringVar(
            root, value="运行评测后，在左侧选择用例查看逐断言明细和基线对比。"
        )
        self.detail_reason_var = tk.StringVar(root, value="")
        self.issue_title_var = tk.StringVar(root, value="门禁诊断")
        self.notice_var = tk.StringVar(root, value="")
        self.guide_title_var = tk.StringVar(root, value="开始使用")
        self.guide_body_var = tk.StringVar(
            root,
            value="1. 选择 gate.yaml，或点击「新建评测项目…」\n"
            "2. 点击「检查配置」离线预检，或「运行评测」\n"
            "3. 没有密钥也可先点「运行示例」体验完整门禁流程",
        )
        self.empty_state_var = tk.StringVar(
            root, value="尚未运行评测\n选择配置后运行评测，或点击「运行示例」查看内置流程。"
        )
        self.progress_var = tk.StringVar(root, value="")
        self._work_kind = ""

        self._build()
        self.config_var.trace_add("write", self._on_config_changed)
        self.language_var.trace_add("write", self._on_language_var_changed)
        self.root.protocol("WM_DELETE_WINDOW", self._close)
        self._clear_results()
        initial = self._input_path(config_path)
        if initial.is_file():
            self._refresh_config_metadata(show_error=False)
        else:
            self.status_var.set(
                self._t(
                    "请选择 gate.yaml 配置文件后运行评测。",
                    "Choose a gate.yaml configuration, then run the gate.",
                )
            )

    def _t(self, zh: str, en: str) -> str:
        return en if self.language == "en" else zh

    def _register_text(self, widget: tk.Misc, zh: str, en: str) -> None:
        self._text_bindings.append((widget, zh, en))

    def _label(
        self,
        parent: tk.Misc,
        zh: str,
        en: str,
        *,
        style: str | None = None,
        foreground: str | None = None,
        takefocus: bool = False,
        **kwargs: object,
    ) -> ttk.Label:
        options: dict[str, object] = {"text": zh, **kwargs}
        if style is not None:
            options["style"] = style
        if foreground is not None:
            options["foreground"] = foreground
        if takefocus:
            options["takefocus"] = True
        widget = ttk.Label(parent, **options)  # type: ignore[arg-type]
        self._register_text(widget, zh, en)
        return widget

    def _button(
        self,
        parent: tk.Misc,
        zh: str,
        en: str,
        *,
        command: Callable[[], object],
        style: str | None = None,
    ) -> ttk.Button:
        options: dict[str, object] = {
            "text": zh,
            "command": command,
            "takefocus": True,
        }
        if style is not None:
            options["style"] = style
        widget = ttk.Button(parent, **options)  # type: ignore[arg-type]
        self._register_text(widget, zh, en)
        return widget

    def _bind_heading(self, tree: ttk.Treeview, column: str, zh: str, en: str) -> None:
        tree.heading(column, text=zh)
        self._heading_bindings.append((tree, column, zh, en))

    def _input_path(self, value: str | Path) -> Path:
        path = Path(value).expanduser()
        if not path.is_absolute():
            path = self._launch_directory / path
        return path.resolve()

    def _px(self, value: int) -> int:
        return self.theme.px(value)

    def _build(self) -> None:
        self.root.title(
            self._t(
                f"promptbarrier {_package_version()} — 提示词回归门禁",
                f"promptbarrier {_package_version()} — Prompt regression gate",
            )
        )
        width = max(1, min(self._px(1280), self.root.winfo_screenwidth() - self._px(54)))
        height = max(1, min(self._px(820), self.root.winfo_screenheight() - self._px(86)))
        self.root.geometry(f"{width}x{height}")
        self.root.minsize(min(width, self._px(1000)), min(height, self._px(680)))
        self.root.configure(background=BACKGROUND)
        self._configure_styles()

        outer = ttk.Frame(self.root, padding=self._px(12))
        outer.pack(fill=tk.BOTH, expand=True)
        outer.columnconfigure(0, weight=1)
        outer.rowconfigure(1, weight=1)

        header = ttk.Frame(outer)
        header.grid(row=0, column=0, sticky="ew", pady=(0, self._px(8)))
        header.columnconfigure(1, weight=1)
        if self._icon_image is not None:
            self._header_icon = self._icon_image.subsample(
                self.theme.icon_subsample_factor(self._icon_image)
            )
            ttk.Label(header, image=self._header_icon).grid(row=0, column=0, padx=(0, self._px(10)))
        self.header_title = self._label(
            header,
            "PromptBarrier · 提示词回归门禁",
            "PromptBarrier · Prompt regression gate",
            style="Title.TLabel",
        )
        self.header_title.grid(row=0, column=1, sticky="w")
        right_header = ttk.Frame(header)
        right_header.grid(row=0, column=2, sticky="e")
        self.header_version = self._label(
            right_header,
            f"v{_package_version()} · 桌面评测工作台",
            f"v{_package_version()} · Desktop workbench",
            style="Muted.TLabel",
        )
        self.header_version.grid(row=0, column=0, sticky="e", padx=(0, self._px(10)))
        self._label(right_header, "界面语言", "Language", style="Muted.TLabel").grid(
            row=0, column=1, sticky="e", padx=(0, self._px(4))
        )
        self.language_combo = ttk.Combobox(
            right_header,
            textvariable=self.language_var,
            values=LANGUAGE_VALUES,
            state="readonly",
            width=8,
            takefocus=True,
        )
        self.language_combo.grid(row=0, column=2, sticky="e")
        self.language_combo.bind("<<ComboboxSelected>>", self._on_language_selected)

        self.main_area = ttk.Panedwindow(outer, orient=tk.HORIZONTAL)
        self.main_area.grid(row=1, column=0, sticky="nsew")
        sidebar = ttk.Frame(self.main_area)
        workspace = ttk.Frame(self.main_area)
        workspace.columnconfigure(0, weight=1)
        workspace.rowconfigure(1, weight=1)
        self.main_area.add(sidebar, weight=0)
        self.main_area.add(workspace, weight=1)
        self._sidebar = sidebar
        self._workspace = workspace
        self._build_inputs(sidebar)
        self._build_dashboard(workspace)
        self._build_results(workspace)
        self._build_footer(outer)

        self.root.bind("<F5>", lambda _event: self.run_evaluation())
        self.root.bind("<Control-Return>", lambda _event: self.run_evaluation())
        self.root.bind("<Control-o>", lambda _event: self._choose_config())
        self.root.bind("<Control-n>", lambda _event: self._new_project())
        self.root.bind("<Control-e>", lambda _event: self._export_report())
        self.root.bind("<Escape>", self._on_escape)
        self.root.after_idle(self._position_sash)

    def _on_escape(self, _event: object | None = None) -> None:
        if self._busy:
            self._cancel_work()

    def _position_sash(self) -> None:
        with contextlib.suppress(tk.TclError):
            if not self._closed:
                self.main_area.sashpos(0, self._px(370))  # type: ignore[no-untyped-call]

    def _configure_styles(self) -> None:
        self.theme.apply()
        self._family = self.theme.family

    def _build_inputs(self, sidebar: ttk.Frame) -> None:
        sidebar.columnconfigure(0, weight=1)
        panel = ttk.Frame(sidebar, padding=self._px(10), style="Panel.TFrame")
        panel.grid(row=0, column=0, sticky="new")
        panel.columnconfigure(0, weight=1)

        self._label(panel, "配置文件", "Configuration", style="Heading.Panel.TLabel").grid(
            row=0, column=0, sticky="w", pady=(0, self._px(4))
        )
        self.config_entry = ttk.Entry(panel, textvariable=self.config_var, takefocus=True)
        self.config_entry.grid(row=1, column=0, sticky="ew")
        self.choose_button = self._button(
            panel,
            "选择 gate.yaml…",
            "Choose gate.yaml…",
            command=self._choose_config,
        )
        self.choose_button.grid(row=2, column=0, sticky="ew", pady=(self._px(5), 0))

        filters = ttk.Frame(panel, style="Panel.TFrame")
        filters.grid(row=3, column=0, sticky="ew", pady=(self._px(10), 0))
        filters.columnconfigure(1, weight=1)
        self._label(filters, "端点筛选", "Endpoint", style="Muted.Panel.TLabel").grid(
            row=0, column=0, sticky="w", padx=(0, self._px(6)), pady=self._px(2)
        )
        self.endpoint_combo = ttk.Combobox(
            filters,
            textvariable=self.endpoint_var,
            values=(ALL_ENDPOINTS,),
            state="readonly",
            width=20,
            takefocus=True,
        )
        self.endpoint_combo.grid(row=0, column=1, sticky="ew", pady=self._px(2))
        self._label(filters, "标签筛选", "Tag", style="Muted.Panel.TLabel").grid(
            row=1, column=0, sticky="w", padx=(0, self._px(6)), pady=self._px(2)
        )
        self.tag_combo = ttk.Combobox(
            filters,
            textvariable=self.tag_var,
            values=(ALL_TAGS,),
            state="readonly",
            width=20,
            takefocus=True,
        )
        self.tag_combo.grid(row=1, column=1, sticky="ew", pady=self._px(2))
        self._label(filters, "导出格式", "Export format", style="Muted.Panel.TLabel").grid(
            row=2, column=0, sticky="w", padx=(0, self._px(6)), pady=self._px(2)
        )
        self.export_format_combo = ttk.Combobox(
            filters,
            textvariable=self.export_format_var,
            values=tuple(EXPORT_FORMATS),
            state="readonly",
            width=14,
            takefocus=True,
        )
        self.export_format_combo.grid(row=2, column=1, sticky="ew", pady=self._px(2))

        ttk.Separator(panel, orient=tk.HORIZONTAL).grid(
            row=4, column=0, sticky="ew", pady=(self._px(10), self._px(8))
        )
        self._label(panel, "密钥检查", "Key check", style="Muted.Panel.TLabel").grid(
            row=5, column=0, sticky="w"
        )
        self.api_key_label = ttk.Label(
            panel,
            textvariable=self.api_key_var,
            style="Muted.Panel.TLabel",
            wraplength=self._px(320),
            justify=tk.LEFT,
        )
        self.api_key_label.grid(row=6, column=0, sticky="w", pady=(self._px(3), 0))

        self.guide_frame = ttk.Frame(panel, style="Panel.TFrame")
        self.guide_frame.grid(row=7, column=0, sticky="ew", pady=(self._px(12), 0))
        self.guide_frame.columnconfigure(0, weight=1)
        self._label(
            self.guide_frame, "开始使用", "Getting started", style="Heading.Panel.TLabel"
        ).grid(row=0, column=0, sticky="w")
        ttk.Label(
            self.guide_frame,
            textvariable=self.guide_body_var,
            style="Muted.Panel.TLabel",
            wraplength=self._px(320),
            justify=tk.LEFT,
        ).grid(row=1, column=0, sticky="w", pady=(self._px(4), 0))

    def _build_dashboard(self, workspace: ttk.Frame) -> None:
        panel = ttk.Frame(workspace, padding=(self._px(10), self._px(8)), style="Panel.TFrame")
        panel.grid(row=0, column=0, sticky="ew", pady=(0, self._px(8)))
        panel.columnconfigure(0, weight=1)
        header = ttk.Frame(panel, style="Panel.TFrame")
        header.grid(row=0, column=0, sticky="ew")
        header.columnconfigure(0, weight=1)
        self._label(header, "评测概览", "Run overview", style="Heading.Panel.TLabel").grid(
            row=0, column=0, sticky="w"
        )
        ttk.Label(
            header,
            textvariable=self.dashboard_endpoint_var,
            style="Muted.Panel.TLabel",
        ).grid(row=0, column=1, sticky="e")

        cards = ttk.Frame(panel, style="Panel.TFrame")
        cards.grid(row=1, column=0, sticky="ew", pady=(self._px(4), self._px(4)))
        card_specs = (
            ("gate", "门禁状态", "Gate result"),
            ("pass_rate", "加权通过率", "Weighted pass rate"),
            ("latency", "P95 延迟", "P95 latency"),
            ("cost", "估算总费用", "Est. total cost"),
        )
        for index, (key, zh, en) in enumerate(card_specs):
            cards.columnconfigure(index, uniform="card", weight=1)
            card = ttk.Frame(cards, style="Panel.TFrame")
            card.grid(row=0, column=index, sticky="ew", padx=(0, self._px(12)))
            card.columnconfigure(0, weight=1)
            self._label(card, zh, en, style="CardTitle.Panel.TLabel").grid(
                row=0, column=0, sticky="w"
            )
            value = ttk.Label(card, text="—", style="CardValue.Panel.TLabel")
            value.grid(row=1, column=0, sticky="w", pady=(self._px(1), 0))
            note = ttk.Label(card, text="—", style="CardNote.Panel.TLabel")
            note.grid(row=2, column=0, sticky="w")
            self.dashboard_cards[key] = value
            self.dashboard_notes[key] = note

        self.status_canvas = tk.Canvas(
            panel,
            height=self._px(7),
            width=1,
            highlightthickness=0,
            background=TOKENS.subtle_bg,
        )
        self.status_canvas.grid(row=2, column=0, sticky="ew")
        self.status_canvas.bind(
            "<Configure>",
            lambda _event: self._draw_status_bar(self.dashboard_data),
        )

        footer = ttk.Frame(panel, style="Panel.TFrame")
        footer.grid(row=3, column=0, sticky="ew", pady=(self._px(4), 0))
        footer.columnconfigure(0, weight=1)
        ttk.Label(footer, textvariable=self.summary_var, style="Muted.Panel.TLabel").grid(
            row=0, column=0, sticky="w"
        )
        ttk.Label(footer, textvariable=self.health_var, style="Muted.Panel.TLabel").grid(
            row=0, column=1, sticky="e"
        )

    def _build_results(self, workspace: ttk.Frame) -> None:
        self.panes = ttk.Panedwindow(workspace, orient=tk.VERTICAL)
        self.panes.grid(row=1, column=0, sticky="nsew")

        top = ttk.Panedwindow(self.panes, orient=tk.HORIZONTAL)
        self.panes.add(top, weight=4)

        cases = ttk.Frame(top, padding=self._px(8), style="Panel.TFrame")
        cases.columnconfigure(0, weight=1)
        cases.rowconfigure(1, weight=1)
        title = ttk.Frame(cases, style="Panel.TFrame")
        title.grid(row=0, column=0, sticky="ew", pady=(0, self._px(5)))
        title.columnconfigure(0, weight=1)
        self._label(title, "用例结果", "Cases", style="Heading.Panel.TLabel").grid(
            row=0, column=0, sticky="w"
        )
        self._label(
            title,
            "选择用例查看逐断言与基线对比",
            "Select a case for assertions and baseline diff",
            style="Muted.Panel.TLabel",
        ).grid(row=0, column=1, sticky="e")
        case_box = ttk.Frame(cases, style="Panel.TFrame")
        case_box.grid(row=1, column=0, sticky="nsew")
        case_box.columnconfigure(0, weight=1)
        case_box.rowconfigure(0, weight=1)
        self.case_tree = ttk.Treeview(
            case_box,
            columns=("status", "case", "endpoint", "samples", "latency", "cost", "reason"),
            show="headings",
            selectmode="browse",
            height=8,
            takefocus=True,
        )
        self.case_tree.grid(row=0, column=0, sticky="nsew")
        self.empty_state_label = ttk.Label(
            case_box,
            textvariable=self.empty_state_var,
            style="Muted.Panel.TLabel",
            justify=tk.CENTER,
            anchor="center",
            wraplength=self._px(360),
        )
        self.empty_state_label.grid(row=0, column=0, sticky="nsew")
        case_scroll = ttk.Scrollbar(case_box, orient=tk.VERTICAL, command=self.case_tree.yview)
        case_scroll.grid(row=0, column=1, sticky="ns")
        self.case_tree.configure(yscrollcommand=case_scroll.set)
        case_columns: tuple[tuple[str, str, str, int, _TreeAnchor], ...] = (
            ("status", "状态", "Status", 64, "center"),
            ("case", "用例", "Case", 170, "w"),
            ("endpoint", "端点", "Endpoint", 120, "w"),
            ("samples", "样本", "Samples", 56, "center"),
            ("latency", "延迟", "Latency", 78, "e"),
            ("cost", "费用", "Cost", 86, "e"),
            ("reason", "原因", "Reason", 220, "w"),
        )
        for column, zh, en, width, anchor in case_columns:
            self._bind_heading(self.case_tree, column, zh, en)
            self.case_tree.column(
                column,
                width=self._px(width),
                minwidth=self._px(40),
                anchor=anchor,
                stretch=column in {"case", "reason"},
            )
        self.case_tree.bind("<<TreeviewSelect>>", self._on_case_select)
        for status, color in STATUS_COLORS.items():
            self.case_tree.tag_configure(status, foreground=color)
        top.add(cases, weight=2)

        details = ttk.Frame(top, padding=self._px(8), style="Panel.TFrame")
        details.columnconfigure(0, weight=1)
        details.rowconfigure(4, weight=2)
        details.rowconfigure(6, weight=1)
        ttk.Label(details, textvariable=self.detail_title_var, style="Heading.Panel.TLabel").grid(
            row=0, column=0, sticky="w"
        )
        ttk.Label(details, textvariable=self.detail_summary_var, style="Muted.Panel.TLabel").grid(
            row=1, column=0, sticky="ew", pady=(self._px(2), 0)
        )
        ttk.Label(
            details,
            textvariable=self.detail_reason_var,
            style="Muted.Panel.TLabel",
            wraplength=self._px(560),
            justify=tk.LEFT,
        ).grid(row=2, column=0, sticky="ew", pady=(self._px(2), 0))
        self._label(details, "逐断言明细", "Assertion details", style="Heading.Panel.TLabel").grid(
            row=3, column=0, sticky="w", pady=(self._px(6), self._px(3))
        )
        assertion_box = ttk.Frame(details, style="Panel.TFrame")
        assertion_box.grid(row=4, column=0, sticky="nsew")
        assertion_box.columnconfigure(0, weight=1)
        assertion_box.rowconfigure(0, weight=1)
        self.assertion_tree = ttk.Treeview(
            assertion_box,
            columns=("label", "type", "status", "score", "reason"),
            show="headings",
            selectmode="browse",
            height=5,
            takefocus=True,
        )
        self.assertion_tree.grid(row=0, column=0, sticky="nsew")
        assertion_scroll = ttk.Scrollbar(
            assertion_box, orient=tk.VERTICAL, command=self.assertion_tree.yview
        )
        assertion_scroll.grid(row=0, column=1, sticky="ns")
        self.assertion_tree.configure(yscrollcommand=assertion_scroll.set)
        assertion_columns: tuple[tuple[str, str, str, int, _TreeAnchor], ...] = (
            ("label", "断言", "Assertion", 130, "w"),
            ("type", "类型", "Type", 90, "w"),
            ("status", "状态", "Status", 56, "center"),
            ("score", "得分", "Score", 52, "center"),
            ("reason", "说明", "Details", 260, "w"),
        )
        for column, zh, en, width, anchor in assertion_columns:
            self._bind_heading(self.assertion_tree, column, zh, en)
            self.assertion_tree.column(
                column,
                width=self._px(width),
                minwidth=self._px(42),
                anchor=anchor,
                stretch=column == "reason",
            )
        for status, color in STATUS_COLORS.items():
            self.assertion_tree.tag_configure(status, foreground=color)
        self._label(details, "基线对比", "Baseline comparison", style="Heading.Panel.TLabel").grid(
            row=5, column=0, sticky="w", pady=(self._px(6), self._px(3))
        )
        baseline_box = ttk.Frame(details, style="Panel.TFrame")
        baseline_box.grid(row=6, column=0, sticky="nsew")
        baseline_box.columnconfigure(0, weight=1)
        baseline_box.rowconfigure(0, weight=1)
        self.baseline_text = tk.Text(
            baseline_box,
            height=5,
            wrap=tk.WORD,
            borderwidth=0,
            relief=tk.FLAT,
            background=BASELINE_BG,
            foreground=TEXT,
            font=(self._family, 9),
            padx=self._px(6),
            pady=self._px(5),
            highlightthickness=1,
            highlightbackground=BORDER,
            highlightcolor=FOCUS,
            state=tk.DISABLED,
            takefocus=True,
        )
        self.baseline_text.grid(row=0, column=0, sticky="nsew")
        baseline_scroll = ttk.Scrollbar(
            baseline_box, orient=tk.VERTICAL, command=self.baseline_text.yview
        )
        baseline_scroll.grid(row=0, column=1, sticky="ns")
        self.baseline_text.configure(yscrollcommand=baseline_scroll.set)
        top.add(details, weight=3)

        issues = ttk.Frame(self.panes, padding=self._px(8), style="Panel.TFrame")
        issues.columnconfigure(0, weight=1)
        issues.rowconfigure(1, weight=1)
        ttk.Label(issues, textvariable=self.issue_title_var, style="Heading.Panel.TLabel").grid(
            row=0, column=0, sticky="w", pady=(0, self._px(4))
        )
        issue_box = ttk.Frame(issues, style="Panel.TFrame")
        issue_box.grid(row=1, column=0, sticky="nsew")
        issue_box.columnconfigure(0, weight=1)
        issue_box.rowconfigure(0, weight=1)
        self.issue_tree = ttk.Treeview(
            issue_box,
            columns=("level", "rule", "location", "message"),
            show="headings",
            selectmode="browse",
            height=4,
            takefocus=True,
        )
        self.issue_tree.grid(row=0, column=0, sticky="nsew")
        issue_scroll = ttk.Scrollbar(issue_box, orient=tk.VERTICAL, command=self.issue_tree.yview)
        issue_scroll.grid(row=0, column=1, sticky="ns")
        self.issue_tree.configure(yscrollcommand=issue_scroll.set)
        issue_columns: tuple[tuple[str, str, str, int, _TreeAnchor], ...] = (
            ("level", "级别", "Level", 64, "center"),
            ("rule", "规则", "Rule", 190, "w"),
            ("location", "位置", "Location", 190, "w"),
            ("message", "说明", "Message", 520, "w"),
        )
        for column, zh, en, width, anchor in issue_columns:
            self._bind_heading(self.issue_tree, column, zh, en)
            self.issue_tree.column(
                column,
                width=self._px(width),
                minwidth=self._px(50),
                anchor=anchor,
                stretch=column == "message",
            )
        for tag, color in {
            "fail": STATUS_COLORS["fail"],
            "warn": STATUS_COLORS["flaky"],
            "error": STATUS_COLORS["error"],
            "info": MUTED,
        }.items():
            self.issue_tree.tag_configure(tag, foreground=color)
        self.issue_tree.bind("<Double-1>", self._on_issue_activate)
        self.issue_tree.bind("<Return>", self._on_issue_activate)
        self.panes.add(issues, weight=1)

    def _build_footer(self, outer: ttk.Frame) -> None:
        footer = ttk.Frame(outer)
        footer.grid(row=2, column=0, sticky="ew", pady=(self._px(8), 0))
        footer.columnconfigure(0, weight=1)
        ttk.Label(footer, textvariable=self.status_var, style="Muted.TLabel").grid(
            row=0, column=0, sticky="w"
        )
        self.notice_label = ttk.Label(
            footer,
            textvariable=self.notice_var,
            style="Muted.TLabel",
            foreground=MUTED,
            wraplength=self._px(820),
            justify=tk.LEFT,
        )
        self.notice_label.grid(row=1, column=0, sticky="w")
        progress_box = ttk.Frame(footer)
        progress_box.grid(row=0, column=1, rowspan=2, sticky="e")
        self.progress = ttk.Progressbar(
            progress_box, mode="indeterminate", length=self._px(150), takefocus=False
        )
        self.progress.grid(row=0, column=0, sticky="e")
        self.progress.grid_remove()
        self.progress_label = ttk.Label(
            progress_box, textvariable=self.progress_var, style="Muted.TLabel"
        )
        self.progress_label.grid(row=1, column=0, sticky="e")
        self.cancel_button = self._button(
            progress_box,
            "取消",
            "Cancel",
            command=self._cancel_work,
        )
        self.cancel_button.grid(row=0, column=1, padx=(self._px(6), 0))
        self.cancel_button.grid_remove()

        actions = ttk.Frame(footer)
        actions.grid(row=2, column=0, columnspan=2, sticky="ew", pady=(self._px(6), 0))
        for index in range(6):
            actions.columnconfigure(index, weight=1)
        self.new_project_button = self._button(
            actions,
            "新建评测项目…",
            "New project…",
            command=self._new_project,
        )
        self.validate_button = self._button(
            actions,
            "检查配置",
            "Validate config",
            command=self._validate_config,
        )
        self.run_button = self._button(
            actions,
            "运行评测  F5",
            "Run gate  F5",
            command=self.run_evaluation,
            style="Accent.TButton",
        )
        self.demo_button = self._button(
            actions,
            "运行示例",
            "Run demo",
            command=self._run_demo,
        )
        self.update_baseline_button = self._button(
            actions,
            "更新基线…",
            "Update baseline…",
            command=self._update_baseline,
        )
        self.export_button = self._button(
            actions,
            "导出报告",
            "Export report",
            command=self._export_report,
        )
        buttons = (
            self.new_project_button,
            self.validate_button,
            self.run_button,
            self.demo_button,
            self.update_baseline_button,
            self.export_button,
        )
        for column, button in enumerate(buttons):
            button.grid(row=0, column=column, padx=(0, self._px(6)), sticky="ew")
        self._controls: tuple[ttk.Widget, ...] = (
            self.config_entry,
            self.choose_button,
            self.new_project_button,
            self.validate_button,
            self.run_button,
            self.demo_button,
            self.update_baseline_button,
            self.export_button,
            self.endpoint_combo,
            self.tag_combo,
            self.export_format_combo,
        )
        self._action_buttons = buttons

    def _all_endpoints(self) -> str:
        return ALL_ENDPOINTS_EN if self.language == "en" else ALL_ENDPOINTS

    def _all_tags(self) -> str:
        return ALL_TAGS_EN if self.language == "en" else ALL_TAGS

    def _set_notice(self, text: str, level: str = "info") -> None:
        self.notice_var.set(text)
        colors = {
            "info": MUTED,
            "ok": TOKENS.pass_color,
            "warn": TOKENS.warn_color,
            "error": TOKENS.fail_color,
        }
        self._notice_level = level
        self.notice_label.configure(foreground=colors.get(level, MUTED))

    def _set_empty_visible(self, visible: bool) -> None:
        self._empty_visible = visible
        if not hasattr(self, "empty_state_label"):
            return
        if visible:
            self.empty_state_label.grid()
            self.empty_state_label.lift()
        else:
            self.empty_state_label.grid_remove()

    def _refresh_guide(self) -> None:
        show = self.gate is None and not self._demo_mode
        self._guide_visible = show
        if show:
            self.guide_frame.grid()
        else:
            self.guide_frame.grid_remove()

    def _on_config_changed(self, *_args: str) -> None:
        if self._setting_config:
            return
        self._exit_demo_mode()
        if self._metadata_after_id is not None:
            with contextlib.suppress(tk.TclError):
                self.root.after_cancel(self._metadata_after_id)
            self._metadata_after_id = None
        self._clear_results()
        self.endpoint_var.set(self._all_endpoints())
        self.tag_var.set(self._all_tags())
        self.api_key_var.set(self._t("未加载配置", "No configuration loaded"))
        self.status_var.set(
            self._t("配置路径已变更，点击运行评测。", "Configuration path changed; run the gate.")
        )
        self._set_notice("")
        self._metadata_after_id = self.root.after(300, self._refresh_config_metadata)
        self._refresh_actions()

    def _refresh_config_metadata(self, *, show_error: bool = False) -> None:
        self._metadata_after_id = None
        path_text = self.config_var.get().strip()
        if not path_text:
            self.settings = None
            self._update_choices(None)
            self.api_key_var.set(self._t("未加载配置", "No configuration loaded"))
            self._refresh_actions()
            return
        try:
            settings = load_config(self._input_path(path_text))
        except ConfigError as exc:
            self.settings = None
            self._update_choices(None)
            self.api_key_var.set(self._t("配置无效", "Invalid configuration"))
            self.issue_title_var.set(self._t("门禁诊断 · 1 条", "Gate diagnostics · 1 item"))
            self._show_issue_message(
                self._t("错误", "Error"),
                self._t("配置加载", "Config load"),
                single_line(str(exc)),
                "error",
            )
            self._set_notice(
                self._t(
                    f"配置错误：{single_line(str(exc))}",
                    f"Configuration error: {single_line(str(exc))}",
                ),
                "error",
            )
            if show_error:
                messagebox.showerror(
                    self._t("配置错误", "Configuration error"), str(exc), parent=self.root
                )
            else:
                self.status_var.set(
                    self._t(
                        "配置加载失败，请检查 gate.yaml。",
                        "Failed to load configuration; check gate.yaml.",
                    )
                )
            self._refresh_actions()
            return
        self.settings = settings
        self._update_choices(settings)
        self._update_api_key_status(settings)
        self._set_notice("")
        if self.gate is None:
            if self.language != "en":
                self.status_var.set(
                    f"配置已加载：{len(settings.endpoints)} 个端点，{len(settings.cases)} 条用例。"
                )
            else:
                self.status_var.set(
                    f"Configuration loaded: {len(settings.endpoints)} endpoints, "
                    f"{len(settings.cases)} cases."
                )
        self._refresh_actions()

    def _update_choices(self, settings: GateConfig | None) -> None:
        endpoints = [endpoint.name for endpoint in settings.endpoints] if settings else []
        tags = sorted({tag for case in settings.cases for tag in case.tags}) if settings else []
        endpoint_all = self._all_endpoints()
        tag_all = self._all_tags()
        endpoint_values = (endpoint_all, *endpoints)
        tag_values = (tag_all, *tags)
        self.endpoint_combo.configure(values=endpoint_values)
        self.tag_combo.configure(values=tag_values)
        current_endpoint = self.endpoint_var.get()
        if (
            current_endpoint in {ALL_ENDPOINTS, ALL_ENDPOINTS_EN, ""}
            or current_endpoint not in endpoint_values
        ):
            self.endpoint_var.set(endpoint_all)
        current_tag = self.tag_var.get()
        if current_tag in {ALL_TAGS, ALL_TAGS_EN, ""} or current_tag not in tag_values:
            self.tag_var.set(tag_all)

    def _update_api_key_status(self, settings: GateConfig | None) -> None:
        if settings is None:
            self.api_key_var.set(self._t("未加载配置", "No configuration loaded"))
            return
        statuses = api_key_statuses(settings)
        self.api_key_var.set(format_api_key_summary(statuses, language=self.language))
        color = TOKENS.warn_color if any(not item.configured for item in statuses) else MUTED
        self.api_key_label.configure(foreground=color)

    def _selected_endpoint(self) -> str | None:
        value = self.endpoint_var.get()
        return None if value in {"", ALL_ENDPOINTS, ALL_ENDPOINTS_EN} else value

    def _selected_tag(self) -> str | None:
        value = self.tag_var.get()
        return None if value in {"", ALL_TAGS, ALL_TAGS_EN} else value

    def _choose_config(self) -> None:
        if self._busy:
            return
        selected = filedialog.askopenfilename(
            parent=self.root,
            title=self._t("选择 gate.yaml 配置", "Choose gate.yaml configuration"),
            filetypes=(
                (self._t("YAML 配置", "YAML configuration"), "*.yaml *.yml"),
                (self._t("所有文件", "All files"), "*.*"),
            ),
        )
        if not selected:
            return
        self._exit_demo_mode()
        if self._metadata_after_id is not None:
            with contextlib.suppress(tk.TclError):
                self.root.after_cancel(self._metadata_after_id)
            self._metadata_after_id = None
        self._setting_config = True
        try:
            self.config_var.set(selected)
        finally:
            self._setting_config = False
        self._clear_results()
        self.endpoint_var.set(self._all_endpoints())
        self.tag_var.set(self._all_tags())
        self._refresh_config_metadata(show_error=True)

    def _new_project(self) -> None:
        if self._busy:
            return
        if self.project_dialog is not None:
            try:
                exists = bool(self.project_dialog.winfo_exists())
            except tk.TclError:
                exists = False
            if exists:
                self.project_dialog.lift()
                self.project_dialog.focus_set()
                return
            self.project_dialog = None
        self.project_dialog = NewProjectDialog(
            self.root,
            base_dir=self._launch_directory,
            on_created=self._on_project_created,
            scale=self._scale,
            language=self.language,
        )

    def _on_project_created(self, created: CreatedProject) -> None:
        self.project_dialog = None
        self._exit_demo_mode()
        if self._metadata_after_id is not None:
            with contextlib.suppress(tk.TclError):
                self.root.after_cancel(self._metadata_after_id)
            self._metadata_after_id = None
        self._setting_config = True
        try:
            self.config_var.set(str(created.config_path))
        finally:
            self._setting_config = False
        self._clear_results()
        self.endpoint_var.set(self._all_endpoints())
        self.tag_var.set(self._all_tags())
        self.controller = GuiController(self._input_path(created.config_path))
        self._refresh_config_metadata(show_error=True)
        if self.settings is not None:
            self.status_var.set(
                f"已创建项目并载入：{created.config_path}"
                if self.language != "en"
                else f"Project created and loaded: {created.config_path}"
            )
            self._set_notice(
                self._t(
                    "项目已创建并载入，可继续检查配置或运行评测。", "Project created and loaded."
                ),
                "ok",
            )

        if self.language != "en":
            lines = [
                "已创建配置",
                str(created.config_path),
                "",
                f"用例：{created.case_id}",
            ]
            if created.variables:
                lines.append("变量：" + "、".join(created.variables))
            if created.api_key_env is None:
                lines.append("密钥环境变量：未设置（端点无需鉴权）")
            else:
                lines.append(f"密钥环境变量：{created.api_key_env}（仅保存变量名，不含密钥值）")
            lines.extend(("", "配置已自动载入，可以运行评测并更新基线。"))
            title = "项目已创建"
        else:
            lines = [
                "Configuration created",
                str(created.config_path),
                "",
                f"Case: {created.case_id}",
            ]
            if created.variables:
                lines.append("Variables: " + ", ".join(created.variables))
            if created.api_key_env is None:
                lines.append("API key environment variable: not set (no authentication required)")
            else:
                lines.append(
                    f"API key environment variable: {created.api_key_env} "
                    "(variable name only, no secret)"
                )
            lines.extend(
                (
                    "",
                    "The configuration was loaded automatically; run the gate "
                    "or update the baseline.",
                )
            )
            title = "Project created"
        messagebox.showinfo(title, "\n".join(lines), parent=self.root)

    def _clear_results(self) -> None:
        self.results = ()
        self.gate = None
        self.dashboard_data = None
        self.rows.clear()
        self.case_results.clear()
        self.issue_rows.clear()
        self.case_tree.delete(*self.case_tree.get_children())
        self.assertion_tree.delete(*self.assertion_tree.get_children())
        self.issue_tree.delete(*self.issue_tree.get_children())
        for key in ("gate", "pass_rate", "latency", "cost"):
            self.dashboard_cards[key].configure(text="—")
            if key == "gate":
                self.dashboard_cards[key].configure(foreground=NOT_RUN_COLOR)
            self.dashboard_notes[key].configure(text="—")
        self.dashboard_endpoint_var.set(self._t("端点：—", "Endpoint: —"))
        self.summary_var.set(self._t("尚未运行评测", "No evaluation yet"))
        self.health_var.set(
            self._t(
                "运行评测后显示通过率与断言统计",
                "Run a gate to see pass rates and assertion counts",
            )
        )
        self.detail_title_var.set(self._t("请选择一条用例", "Select a case"))
        self.detail_summary_var.set(
            self._t(
                "运行评测后，在左侧选择用例查看逐断言明细和基线对比。",
                "Run a gate, then select a case to inspect assertions and baseline differences.",
            )
        )
        self.detail_reason_var.set("")
        self.issue_title_var.set(self._t("门禁诊断", "Gate diagnostics"))
        self._set_text(self.baseline_text, "—")
        self.status_canvas.delete("all")
        self._set_empty_visible(True)
        self._refresh_guide()
        self._refresh_actions()

    def _show_issue_message(self, level_label: str, rule: str, message: str, tag: str) -> None:
        self.issue_rows.clear()
        self.issue_tree.delete(*self.issue_tree.get_children())
        self.issue_tree.insert(
            "",
            tk.END,
            iid="issue-placeholder",
            values=(level_label, rule, "—", message),
            tags=(tag,),
        )
        self.issue_rows["issue-placeholder"] = None

    def run_evaluation(self) -> None:
        if self._busy:
            return
        path_text = self.config_var.get().strip()
        if not path_text:
            messagebox.showwarning(
                self._t("缺少配置", "Missing configuration"),
                self._t("请选择 gate.yaml 配置文件。", "Choose a gate.yaml configuration."),
                parent=self.root,
            )
            return
        if self._demo_mode:
            self._exit_demo_mode()
            self._clear_results()
        controller = GuiController(self._input_path(path_text))
        endpoint_name = self._selected_endpoint()
        tag = self._selected_tag()
        self.summary_var.set(self._t("评测中…", "Running…"))
        self._set_notice(
            self._t("正在评测端点并检查门禁。", "Running endpoints and checking the gate.")
        )
        self._start_work(
            partial(controller.run, endpoint_name=endpoint_name, tag=tag),
            partial(self._on_run_finished, controller),
            self._t("正在评测端点并检查门禁…", "Evaluating endpoints and checking the gate…"),
            self._t("评测失败", "Evaluation failed"),
        )

    def _on_run_finished(self, controller: GuiController, run: GuiRun) -> None:
        self.controller = controller
        self._render_run(run.settings, run.results, run.gate)
        data = self.dashboard_data
        gate_label = data.gate_label if data is not None else self._t("未知", "Unknown")
        if self.language == "en":
            self.status_var.set(
                f"Evaluation finished: gate {gate_label}, {len(run.results)} case results."
            )
        else:
            self.status_var.set(f"评测完成：门禁{gate_label}，共 {len(run.results)} 条用例结果。")
        self._set_notice(
            self._t("评测完成，结果已更新。", "Evaluation finished; results updated."),
            "ok",
        )

    def _run_demo(self) -> None:
        if self._busy:
            return
        self._set_notice(
            self._t("正在运行内置客服摘要示例。", "Running the built-in support demo.")
        )
        self._start_work(
            run_demo,
            self._on_demo_finished,
            self._t("正在运行内置客服摘要示例…", "Running the built-in support summary demo…"),
            self._t("示例运行失败", "Demo failed"),
        )

    def _on_demo_finished(self, demo_run: DemoRun) -> None:
        scenario = demo_run.blocking_scenario
        self.demo_run = demo_run
        self._demo_mode = True
        controller = GuiController(self._input_path(self.config_var.get().strip() or "gate.yaml"))
        controller.settings = scenario.settings
        controller.results = scenario.results
        controller.gate = scenario.gate
        self.controller = controller
        self._render_run(scenario.settings, scenario.results, scenario.gate)
        self.status_var.set(self._demo_status_text(demo_run))
        self._set_notice(
            self._t(
                "示例运行完成；已禁用更新基线。",
                "Demo completed; baseline updates are disabled in demo mode.",
            ),
            "ok",
        )

    def _demo_status_text(self, demo_run: DemoRun) -> str:
        labels = {
            "normal": ("正常", "Normal"),
            "privacy-leak": ("邮箱泄露", "Email leak"),
            "recovered": ("恢复", "Recovered"),
        }
        parts: list[str] = []
        for scenario in demo_run.scenarios:
            passed = sum(result.status == "pass" for result in scenario.results)
            outcome = (
                self._t("通过", "passed")
                if scenario.gate.exit_code == 0
                else self._t("阻断", "blocked")
            )
            zh_label, en_label = labels.get(scenario.id, (scenario.title, scenario.title))
            label = en_label if self.language == "en" else zh_label
            parts.append(f"{label} {passed}/{len(scenario.results)} {outcome}")
        prefix = "Demo: " if self.language == "en" else "示例："
        return prefix + " → ".join(parts)

    def _validate_config(self) -> None:
        if self._busy:
            return
        path_text = self.config_var.get().strip()
        if not path_text:
            messagebox.showwarning(
                self._t("缺少配置", "Missing configuration"),
                self._t("请选择 gate.yaml 配置文件。", "Choose a gate.yaml configuration."),
                parent=self.root,
            )
            return
        path = self._input_path(path_text)
        self._set_notice(self._t("正在离线检查配置。", "Validating configuration offline."))
        self._start_work(
            partial(validate_config, path),
            self._on_validation_finished,
            self._t("正在离线检查配置…", "Validating configuration offline…"),
            self._t("配置检查失败", "Configuration check failed"),
        )

    def _on_validation_finished(self, report: ValidationReport) -> None:
        zh = self.language != "en"
        error_word = "错误" if zh else "Error"
        warn_word = "告警" if zh else "Warning"
        info_word = "信息" if zh else "Info"
        rows: list[tuple[str, str, str, str, str]] = []
        for diagnostic in (*report.errors, *report.warnings):
            rows.append(
                (
                    error_word if diagnostic.level == "error" else warn_word,
                    diagnostic.rule,
                    diagnostic.location,
                    single_line(diagnostic.message),
                    "error" if diagnostic.level == "error" else "warn",
                )
            )
        for environment in report.environment:
            if environment.status == "configured":
                rows.append(
                    (
                        info_word,
                        "环境变量" if zh else "Environment",
                        f"{environment.endpoint} / {environment.variable}",
                        "已设置" if zh else "Set",
                        "info",
                    )
                )
        if report.baseline_status == "valid" and report.baseline_path is not None:
            rows.append(
                (
                    info_word,
                    "基线" if zh else "Baseline",
                    str(report.baseline_path),
                    "基线文件有效" if zh else "Baseline file is valid",
                    "info",
                )
            )
        self.issue_rows.clear()
        self.issue_tree.delete(*self.issue_tree.get_children())
        if rows:
            for index, (level, rule, location, message, tag) in enumerate(rows):
                self.issue_tree.insert(
                    "",
                    tk.END,
                    iid=f"validation-{index}",
                    values=(level, rule, location, message),
                    tags=(tag,),
                )
                self.issue_rows[f"validation-{index}"] = None
        else:
            self._show_issue_message(
                info_word,
                "通过" if zh else "Pass",
                "未发现配置问题。" if zh else "No configuration issues found.",
                "info",
            )

        errors = len(report.errors)
        warnings = len(report.warnings)
        if zh:
            if errors:
                title = f"配置检查 · {errors} 个错误"
                if warnings:
                    title += f" · {warnings} 个告警"
                self.issue_title_var.set(title)
                summary = f"配置检查未通过：{errors} 个错误"
                if warnings:
                    summary += f"，{warnings} 个告警"
                self.status_var.set(summary + "，请查看诊断。")
                self._set_notice(summary + "。", "error")
            elif warnings:
                self.issue_title_var.set(f"配置检查 · 通过（{warnings} 个告警）")
                summary = (
                    f"配置检查通过：{report.endpoints} 个端点，{report.cases} 条用例，"
                    f"{warnings} 个告警。"
                )
                self.status_var.set(summary)
                self._set_notice(summary, "warn")
            else:
                self.issue_title_var.set("配置检查 · 通过")
                summary = f"配置检查通过：{report.endpoints} 个端点，{report.cases} 条用例。"
                self.status_var.set(summary)
                self._set_notice(summary, "ok")
        else:
            if errors:
                title = f"Config check · {errors} error(s)"
                if warnings:
                    title += f" · {warnings} warning(s)"
                self.issue_title_var.set(title)
                summary = f"Configuration check failed: {errors} error(s)"
                if warnings:
                    summary += f", {warnings} warning(s)"
                self.status_var.set(summary + "; see diagnostics.")
                self._set_notice(summary + ".", "error")
            elif warnings:
                self.issue_title_var.set(f"Config check · passed ({warnings} warning(s))")
                summary = (
                    f"Configuration check passed: {report.endpoints} endpoints, "
                    f"{report.cases} cases, {warnings} warning(s)."
                )
                self.status_var.set(summary)
                self._set_notice(summary, "warn")
            else:
                self.issue_title_var.set("Config check · passed")
                summary = (
                    f"Configuration check passed: {report.endpoints} endpoints, "
                    f"{report.cases} cases."
                )
                self.status_var.set(summary)
                self._set_notice(summary, "ok")
        self._refresh_actions()

    def _exit_demo_mode(self) -> None:
        if not self._demo_mode and self.demo_run is None:
            return
        self._demo_mode = False
        self.demo_run = None
        self._refresh_guide()
        self._refresh_actions()

    def _render_run(
        self,
        settings: GateConfig,
        results: Sequence[CaseResult],
        gate: GateResult,
    ) -> None:
        zh = self.language != "en"
        self.settings = settings
        self.results = tuple(results)
        self.gate = gate
        self._update_choices(settings)
        self._update_api_key_status(settings)

        data = build_dashboard(
            results, gate, endpoint_name=self._selected_endpoint(), language=self.language
        )
        self.dashboard_data = data
        self.dashboard_cards["gate"].configure(text=data.gate_label, foreground=data.gate_color)
        self.dashboard_notes["gate"].configure(text=data.gate_detail)
        self.dashboard_cards["pass_rate"].configure(text=format_percent(data.pass_rate))
        self.dashboard_notes["pass_rate"].configure(
            text=self._delta_note(
                format_percent_delta(data.pass_rate_delta), data.baseline_available
            )
        )
        self.dashboard_cards["latency"].configure(text=format_latency(data.p95_latency_ms))
        self.dashboard_notes["latency"].configure(
            text=self._delta_note(
                format_latency_delta(data.p95_latency_delta_ms), data.baseline_available
            )
        )
        self.dashboard_cards["cost"].configure(text=format_cost(data.total_cost_usd))
        self.dashboard_notes["cost"].configure(
            text=self._delta_note(
                format_cost_delta(data.total_cost_delta_usd, data.total_cost_increase_pct),
                data.baseline_available,
            )
        )
        if data.endpoint is not None:
            self.dashboard_endpoint_var.set(
                f"展示端点：{data.endpoint}" if zh else f"Endpoint: {data.endpoint}"
            )
        else:
            self.dashboard_endpoint_var.set(self._t("端点：—", "Endpoint: —"))
        counts = data.status_counts
        if zh:
            self.summary_var.set(
                f"通过 {counts['pass']} · 不稳定 {counts['flaky']} · "
                f"失败 {counts['fail']} · 错误 {counts['error']}"
            )
        else:
            self.summary_var.set(
                f"Pass {counts['pass']} · Flaky {counts['flaky']} · "
                f"Fail {counts['fail']} · Error {counts['error']}"
            )
        if zh:
            health = (
                f"用例 {data.total_cases} · 断言 "
                f"{data.passed_assertions}/{data.total_assertions} 通过"
            )
            if data.failed_assertions or data.errored_assertions:
                health += f"（失败 {data.failed_assertions} · 错误 {data.errored_assertions}）"
            if data.cases_digest_changed:
                health += " · 用例指纹已变化"
        else:
            health = (
                f"Cases {data.total_cases} · Assertions {data.passed_assertions}/"
                f"{data.total_assertions} passed"
            )
            if data.failed_assertions or data.errored_assertions:
                health += f" (failed {data.failed_assertions} · error {data.errored_assertions})"
            if data.cases_digest_changed:
                health += " · case digest changed"
        self.health_var.set(health)
        self._draw_status_bar(data)

        self.case_tree.delete(*self.case_tree.get_children())
        self.rows.clear()
        self.case_results.clear()
        rows = build_case_rows(results, settings, language=self.language)
        for index, (row, result) in enumerate(zip(rows, results, strict=True)):
            iid = f"case-{index}"
            self.rows[iid] = row
            self.case_results[iid] = result
            self.case_tree.insert(
                "",
                tk.END,
                iid=iid,
                values=(
                    row.status_label,
                    row.case_id,
                    row.endpoint,
                    row.samples,
                    format_latency(row.latency_ms),
                    format_cost(row.cost_usd),
                    row.reason or "—",
                ),
                tags=(row.status,),
            )
        children = self.case_tree.get_children()
        if children:
            self.case_tree.selection_set(children[0])
            self.case_tree.focus(children[0])
            self.case_tree.see(children[0])
        self._on_case_select()
        self._set_empty_visible(not bool(children))

        issues = build_gate_issues(gate, language=self.language)
        self.issue_rows.clear()
        self.issue_tree.delete(*self.issue_tree.get_children())
        self.issue_title_var.set(
            f"门禁诊断 · {len(issues)} 条" if zh else f"Gate diagnostics · {len(issues)} item(s)"
        )
        if issues:
            for index, issue in enumerate(issues):
                iid = f"issue-{index}"
                self.issue_tree.insert(
                    "",
                    tk.END,
                    iid=iid,
                    values=(issue.level_label, issue.rule, issue.location, issue.message),
                    tags=(issue.level,),
                )
                self.issue_rows[iid] = issue
        elif gate.exit_code in {2, 3}:
            self.issue_title_var.set(self._t("门禁诊断 · 1 条", "Gate diagnostics · 1 item"))
            self._show_issue_message(
                self._t("错误", "Error"),
                self._t("评测执行", "Evaluation"),
                self._t(
                    "评测未完成，请查看用例结果中的错误原因。",
                    "Evaluation incomplete; see case error details.",
                ),
                "error",
            )
        elif gate.exit_code == 1:
            self.issue_title_var.set(self._t("门禁诊断 · 1 条", "Gate diagnostics · 1 item"))
            self._show_issue_message(
                self._t("阻断", "Block"),
                self._t("门禁阈值", "Gate thresholds"),
                self._t(
                    "门禁未通过，请查看用例结果与阈值配置。",
                    "Gate failed; review case results and thresholds.",
                ),
                "fail",
            )
        else:
            self._show_issue_message(
                self._t("信息", "Info"),
                self._t("无", "None"),
                self._t("未发现门禁告警或阻断项。", "No gate warnings or blocks found."),
                "info",
            )
        self._refresh_guide()
        self._refresh_actions()

    def _delta_note(self, text: str, baseline_available: bool) -> str:
        return text if baseline_available else self._t("无基线对比", "No baseline comparison")

    def _on_case_select(self, _event: object | None = None) -> None:
        selection = self.case_tree.selection()
        if not selection:
            self.assertion_tree.delete(*self.assertion_tree.get_children())
            self.detail_title_var.set(self._t("请选择一条用例", "Select a case"))
            self.detail_summary_var.set(
                self._t(
                    "运行评测后，在左侧选择用例查看逐断言明细和基线对比。",
                    "Run a gate, then select a case to inspect assertions "
                    "and baseline differences.",
                )
            )
            self.detail_reason_var.set("")
            self._set_text(self.baseline_text, "—")
            return
        iid = selection[0]
        row = self.rows.get(iid)
        result = self.case_results.get(iid)
        if row is None or result is None:
            return
        detail = build_case_detail(result, self.gate, cost_usd=row.cost_usd, language=self.language)
        self.detail_title_var.set(detail.title)
        summary = detail.summary
        if row.cost_usd is None:
            summary += self._t(" · 费用 未知", " · cost unknown")
        self.detail_summary_var.set(summary)
        zh = self.language != "en"
        meta = [f"权重 {row.weight}" if zh else f"Weight {row.weight}"]
        if row.tags:
            meta.append(
                ("标签 " if zh else "Tags ") + ("、".join(row.tags) if zh else ", ".join(row.tags))
            )
        lines = [" · ".join(meta)]
        if row.description:
            lines.append(f"说明：{row.description}" if zh else f"Description: {row.description}")
        if row.reason:
            lines.append(f"原因：{row.reason}" if zh else f"Reason: {row.reason}")
        self.detail_reason_var.set("\n".join(lines))
        self.assertion_tree.delete(*self.assertion_tree.get_children())
        for index, assertion in enumerate(detail.assertions):
            self.assertion_tree.insert(
                "",
                tk.END,
                iid=f"assertion-{index}",
                values=(
                    assertion.label,
                    assertion.type,
                    assertion.status_label,
                    assertion.score_text,
                    assertion.reason or "—",
                ),
                tags=(assertion.status,),
            )
        self._set_text(self.baseline_text, detail.baseline_text)

    def _on_issue_activate(self, _event: object | None = None) -> None:
        selection = self.issue_tree.selection()
        if not selection:
            return
        issue = self.issue_rows.get(selection[0])
        if issue is None or not issue.case_id:
            self._set_notice(
                self._t(
                    "该诊断未关联具体用例。",
                    "This diagnostic is not linked to a case.",
                ),
                "warn",
            )
            return
        target: str | None = None
        for iid, row in self.rows.items():
            if row.case_id != issue.case_id:
                continue
            if issue.endpoint is not None and row.endpoint != issue.endpoint:
                continue
            target = iid
            break
        if target is None:
            self._set_notice(
                self._t(
                    f"当前结果中未找到用例 {issue.case_id}。",
                    f"Case {issue.case_id} was not found in the current results.",
                ),
                "warn",
            )
            return
        self.case_tree.selection_set(target)
        self.case_tree.focus(target)
        self.case_tree.see(target)
        self._on_case_select()
        result = self.case_results.get(target)
        if result is not None:
            flat_statuses: list[str] = []
            for sample in result.samples:
                if sample.assertion_results:
                    flat_statuses.extend(outcome.status for outcome in sample.assertion_results)
                else:
                    flat_statuses.append(sample.status)
            failed_index = next(
                (
                    index
                    for index, status in enumerate(flat_statuses)
                    if status in {"fail", "error"}
                ),
                None,
            )
            if failed_index is not None:
                assertion_id = f"assertion-{failed_index}"
                if self.assertion_tree.exists(assertion_id):
                    self.assertion_tree.selection_set(assertion_id)
                    self.assertion_tree.focus(assertion_id)
                    self.assertion_tree.see(assertion_id)
        self._set_notice(
            self._t(
                f"已定位到用例 {issue.case_id}。",
                f"Jumped to case {issue.case_id}.",
            ),
            "info",
        )

    def _draw_status_bar(self, data: DashboardData | None) -> None:
        canvas = self.status_canvas
        canvas.delete("all")
        if data is None or data.total_cases <= 0:
            return
        width = max(canvas.winfo_width(), 1)
        height = self._px(7)
        cumulative = 0
        for _status, _label, count, color in status_segments(
            data.status_counts, language=self.language
        ):
            if count <= 0:
                continue
            start = round(width * cumulative / data.total_cases)
            cumulative += count
            end = round(width * cumulative / data.total_cases)
            if end > start:
                canvas.create_rectangle(start, 0, end, height, fill=color, outline="")

    def _update_baseline(self) -> None:
        if self._busy or self._demo_mode:
            return
        path_text = self.config_var.get().strip()
        if not path_text:
            messagebox.showwarning(
                self._t("缺少配置", "Missing configuration"),
                self._t("请选择 gate.yaml 配置文件。", "Choose a gate.yaml configuration."),
                parent=self.root,
            )
            return
        controller = GuiController(self._input_path(path_text))
        try:
            target = controller.baseline_target_path()
        except ConfigError as exc:
            messagebox.showerror(
                self._t("配置错误", "Configuration error"), str(exc), parent=self.root
            )
            return
        if self.language != "en":
            prompt = (
                "将完整评测所有端点和用例，并在执行无错误时覆盖基线文件：\n"
                f"{target}\n\n"
                "请填写本次更新基线的原因（必填）："
            )
        else:
            prompt = (
                "This will evaluate all endpoints and cases, then replace the baseline "
                "when there are no execution errors://n"
                f"{target}\n\n"
                "Enter a reason for updating the baseline (required):"
            )
        reason = simpledialog.askstring(
            self._t("更新基线", "Update baseline"), prompt, parent=self.root
        )
        if reason is None:
            return
        cleaned = reason.strip()
        if not cleaned:
            messagebox.showwarning(
                self._t("缺少原因", "Missing reason"),
                self._t("请填写更新基线的原因。", "Enter a reason for updating the baseline."),
                parent=self.root,
            )
            return
        self._set_notice(
            self._t("正在全量评测并更新基线。", "Evaluating all cases and updating the baseline.")
        )
        self._start_work(
            partial(controller.update_baseline, cleaned),
            partial(self._on_baseline_updated, controller),
            self._t("正在全量评测并更新基线…", "Evaluating all cases and updating the baseline…"),
            self._t("更新基线失败", "Baseline update failed"),
        )

    def _on_baseline_updated(
        self, controller: GuiController, outcome: BaselineUpdateOutcome
    ) -> None:
        self.controller = controller
        self._render_run(outcome.settings, outcome.results, outcome.gate)
        if outcome.written:
            if self.language != "en":
                message = f"基线已写入\n{outcome.target}\n\n原因：{outcome.reason}"
                if outcome.exit_code != 0:
                    label = GATE_STATUS_LABELS.get(outcome.exit_code, f"退出码 {outcome.exit_code}")
                    message += f"\n\n当前门禁状态：{label}"
                title = "基线已更新"
                status = f"基线已更新：{outcome.target}"
            else:
                message = f"Baseline written\n{outcome.target}\n\nReason: {outcome.reason}"
                if outcome.exit_code != 0:
                    message += f"\n\nCurrent gate: {gate_status_label('en', outcome.exit_code)}"
                title = "Baseline updated"
                status = f"Baseline updated: {outcome.target}"
            messagebox.showinfo(title, message, parent=self.root)
            self.status_var.set(status)
            self._set_notice(status, "ok")
        else:
            if self.language != "en":
                title = "基线未写入"
                message = (
                    f"评测存在执行错误（退出码 {outcome.exit_code}），已保留原基线。\n"
                    "请查看用例结果与门禁诊断。"
                )
                status = "评测存在执行错误，基线未写入。"
            else:
                title = "Baseline not written"
                message = (
                    f"Execution errors occurred (exit code {outcome.exit_code}); "
                    "the existing baseline was kept.\n"
                    "Review case results and gate diagnostics."
                )
                status = "Execution errors occurred; baseline not written."
            messagebox.showwarning(title, message, parent=self.root)
            self.status_var.set(status)
            self._set_notice(status, "error")

    def _export_report(self) -> None:
        if self._busy:
            return
        if self.gate is None or not self.results:
            messagebox.showwarning(
                self._t("没有可导出的结果", "Nothing to export"),
                self._t(
                    "请先运行评测，再导出报告。", "Run an evaluation before exporting a report."
                ),
                parent=self.root,
            )
            return
        label = self.export_format_var.get()
        if label not in EXPORT_FORMATS:
            label = "Markdown"
        output_format, extension, initialfile = EXPORT_FORMATS[label]
        path = filedialog.asksaveasfilename(
            parent=self.root,
            title=self._t(f"导出 {label} 报告", f"Export {label} report"),
            defaultextension=extension,
            initialfile=initialfile,
            filetypes=(
                (f"{label} " + self._t("报告", "report"), f"*{extension}"),
                (self._t("所有文件", "All files"), "*.*"),
            ),
        )
        if not path:
            return
        try:
            report = self.controller.render_report(output_format)
            replace_text(Path(path), report)
        except (ConfigError, OSError) as exc:
            messagebox.showerror(self._t("导出失败", "Export failed"), str(exc), parent=self.root)
            self._set_notice(self._t(f"导出失败：{exc}", f"Export failed: {exc}"), "error")
            return
        message = (
            f"{label} 报告已写入\n{path}"
            if self.language != "en"
            else f"{label} report written to\n{path}"
        )
        messagebox.showinfo(self._t("导出完成", "Export complete"), message, parent=self.root)
        status = (
            f"已导出 {label} 报告：{path}"
            if self.language != "en"
            else f"Exported {label} report: {path}"
        )
        self.status_var.set(status)
        self._set_notice(status, "ok")

    def _start_work(
        self,
        work: Callable[[], _Result],
        on_success: Callable[[_Result], None],
        status: str,
        failure_title: str,
    ) -> None:
        if self._busy:
            return
        self._work_token += 1
        token = self._work_token
        self._set_busy(True)
        self.status_var.set(status)
        future: Future[_Result] = Future()
        try:
            Thread(target=_run_work, args=(work, future), daemon=True).start()
        except RuntimeError as exc:
            future.set_exception(exc)
        self._poll_id = self.root.after(
            40, partial(self._poll_work, future, on_success, failure_title, token=token)
        )

    def _update_progress_label(self) -> None:
        if self._busy and self._work_started_at:
            elapsed = max(0.0, monotonic() - self._work_started_at)
            self.progress_var.set(f"{elapsed:.1f}s")

    def _poll_work(
        self,
        future: Future[_Result],
        on_success: Callable[[_Result], None],
        failure_title: str,
        *,
        token: int | None = None,
    ) -> None:
        if self._closed:
            self._poll_id = None
            return
        if token is not None and token != self._work_token:
            self._poll_id = None
            return
        if not future.done():
            self._update_progress_label()
            self._poll_id = self.root.after(
                40, partial(self._poll_work, future, on_success, failure_title, token=token)
            )
            return
        self._poll_id = None
        self._set_busy(False)
        try:
            result = future.result()
        except Exception as exc:
            self.status_var.set(f"{failure_title}：{exc}")
            self._set_notice(f"{failure_title}：{exc}", "error")
            messagebox.showerror(failure_title, str(exc), parent=self.root)
            self._refresh_actions()
        else:
            on_success(result)

    def _cancel_work(self) -> None:
        if not self._busy:
            return
        self._work_token += 1
        if self._poll_id is not None:
            with contextlib.suppress(tk.TclError):
                self.root.after_cancel(self._poll_id)
            self._poll_id = None
        self._set_busy(False)
        status = self._t("已取消当前操作。", "Cancelled the current operation.")
        self.status_var.set(status)
        self._set_notice(status, "warn")
        self._refresh_guide()
        self._refresh_actions()

    def _set_busy(self, busy: bool) -> None:
        self._busy = busy
        for control in self._controls:
            control.state(["disabled" if busy else "!disabled"])
        if busy:
            self._work_started_at = monotonic()
            self.progress.grid()
            self.progress.start(25)
            self.cancel_button.grid()
            self.progress_var.set("0.0s")
        else:
            self._work_started_at = 0.0
            self.progress.stop()
            self.progress.grid_remove()
            self.cancel_button.grid_remove()
            self.progress_var.set("")
        self._refresh_actions()

    def _refresh_actions(self) -> None:
        if self._busy:
            for button in (
                self.choose_button,
                self.new_project_button,
                self.validate_button,
                self.run_button,
                self.demo_button,
                self.update_baseline_button,
                self.export_button,
            ):
                button.state(["disabled"])
            self.export_button.state(["disabled"])
            self.cancel_button.state(["!disabled"])
            return
        path_text = self.config_var.get().strip()
        has_path = bool(path_text)
        config_exists = has_path and self._input_path(path_text).is_file()
        valid_config = has_path and self.settings is not None
        self.choose_button.state(["!disabled"])
        self.new_project_button.state(["!disabled"])
        self.demo_button.state(["!disabled"])
        self.validate_button.state(["!disabled" if config_exists else "disabled"])
        self.run_button.state(["!disabled" if valid_config else "disabled"])
        self.update_baseline_button.state(
            ["!disabled" if valid_config and not self._demo_mode else "disabled"]
        )
        can_export = self.gate is not None and bool(self.results)
        self.export_button.state(["!disabled" if can_export else "disabled"])
        self.cancel_button.state(["disabled"])

    def _on_language_var_changed(self, *_args: str) -> None:
        self._apply_language()

    def _on_language_selected(self, _event: object | None = None) -> None:
        self._apply_language()

    def _apply_language(self) -> None:
        target = "en" if self.language_var.get() == "English" else "zh"
        if target == self.language:
            return
        self.language = target
        for widget, zh, en in self._text_bindings:
            with contextlib.suppress(tk.TclError):
                cast(Any, widget).configure(text=en if target == "en" else zh)
        for tree, column, zh, en in self._heading_bindings:
            tree.heading(column, text=en if target == "en" else zh)
        self.root.title(
            self._t(
                f"promptbarrier {_package_version()} — 提示词回归门禁",
                f"promptbarrier {_package_version()} — Prompt regression gate",
            )
        )
        self.guide_title_var.set(self._t("开始使用", "Getting started"))
        self.guide_body_var.set(
            self._t(
                "1. 选择 gate.yaml，或点击「新建评测项目…」\n"
                "2. 点击「检查配置」离线预检，或「运行评测」\n"
                "3. 没有密钥也可先点「运行示例」体验完整门禁流程",
                "1. Choose gate.yaml, or click “New project…”\n"
                "2. Click “Validate config” for an offline check, or “Run gate”\n"
                "3. Without keys, click “Run demo” to try the full gate flow",
            )
        )
        self.empty_state_var.set(
            self._t(
                "尚未运行评测\n选择配置后运行评测，或点击「运行示例」查看内置流程。",
                "No evaluation yet\nChoose a configuration and run the gate, "
                "or click “Run demo” to try the built-in flow.",
            )
        )
        self._update_choices(self.settings)
        if self._demo_mode and self.demo_run is not None:
            self._on_demo_finished(self.demo_run)
        elif self.gate is not None and self.results and self.settings is not None:
            self._render_run(self.settings, self.results, self.gate)
        else:
            self._clear_results()
            if self.settings is not None:
                if target == "zh":
                    self.status_var.set(
                        f"配置已加载：{len(self.settings.endpoints)} 个端点，"
                        f"{len(self.settings.cases)} 条用例。"
                    )
                else:
                    self.status_var.set(
                        f"Configuration loaded: {len(self.settings.endpoints)} endpoints, "
                        f"{len(self.settings.cases)} cases."
                    )
                self._update_api_key_status(self.settings)
            elif self.config_var.get().strip():
                self.status_var.set(
                    self._t(
                        "请选择 gate.yaml 配置文件后运行评测。",
                        "Choose a gate.yaml configuration, then run the gate.",
                    )
                )
            else:
                self.status_var.set(
                    self._t(
                        "请选择 gate.yaml 配置文件后运行评测。",
                        "Choose a gate.yaml configuration, then run the gate.",
                    )
                )
        self._refresh_guide()
        self._refresh_actions()

    @staticmethod
    def _set_text(widget: tk.Text, text: str) -> None:
        widget.configure(state=tk.NORMAL)
        widget.delete("1.0", tk.END)
        widget.insert("1.0", text)
        widget.yview_moveto(0)
        widget.configure(state=tk.DISABLED)

    def _close(self) -> None:
        if self._closed:
            return
        self._closed = True
        for after_id in (self._poll_id, self._metadata_after_id):
            if after_id is not None:
                with contextlib.suppress(tk.TclError):
                    self.root.after_cancel(after_id)
        self._poll_id = None
        self._metadata_after_id = None
        with contextlib.suppress(tk.TclError):
            self.root.destroy()


def run_gui(config_path: str | Path = "gate.yaml") -> int:
    """Open the desktop application and run the Tk event loop."""

    _enable_high_dpi()
    root = tk.Tk()
    try:
        ensure_gui_font_support(root)
        PromptBarrierApp(root, config_path=config_path)
        root.mainloop()
    finally:
        with contextlib.suppress(tk.TclError):
            root.destroy()
    return 0
