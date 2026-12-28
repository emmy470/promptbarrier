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
from math import ceil
from pathlib import Path
from threading import Thread
from tkinter import filedialog, messagebox, simpledialog, ttk
from tkinter import font as tkfont
from typing import Literal, TypeVar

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
    status_segments,
)
from promptbarrier.gui_model import (
    BaselineUpdateOutcome,
    CaseRow,
    GuiController,
    GuiRun,
    api_key_statuses,
    build_case_detail,
    build_case_rows,
    build_gate_issues,
    format_api_key_summary,
)
from promptbarrier.gui_project import NewProjectDialog
from promptbarrier.models import GateConfig
from promptbarrier.project import CreatedProject
from promptbarrier.report import OutputFormat
from promptbarrier.report.common import single_line
from promptbarrier.runner.evaluation import CaseResult
from promptbarrier.validation import ValidationReport, validate_config

BACKGROUND = "#edf2f8"
SURFACE = "#ffffff"
TEXT = "#172b44"
MUTED = "#475a71"
BORDER = "#c9d6e6"
ACCENT = "#1558a7"
FOCUS = "#2876cf"
BASELINE_BG = "#f6f9fc"
ALL_ENDPOINTS = "全部端点"
ALL_TAGS = "全部标签"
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
    """Verify that Tk can create a window and return its Tcl/Tk version."""

    root = tk.Tk()
    root.withdraw()
    try:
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
        self.controller = GuiController(self._input_path(config_path))
        self.settings: GateConfig | None = None
        self.results: tuple[CaseResult, ...] = ()
        self.gate: GateResult | None = None
        self.rows: dict[str, CaseRow] = {}
        self.case_results: dict[str, CaseResult] = {}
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
        self._scale = max(1.0, self.root.winfo_fpixels("1i") / 96)
        self._icon_image = _set_window_icon(root)
        self._header_icon: tk.PhotoImage | None = None
        self.project_dialog: NewProjectDialog | None = None

        self.config_var = tk.StringVar(root, value=str(config_path))
        self.endpoint_var = tk.StringVar(root, value=ALL_ENDPOINTS)
        self.tag_var = tk.StringVar(root, value=ALL_TAGS)
        self.export_format_var = tk.StringVar(root, value="Markdown")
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

        self._build()
        self.config_var.trace_add("write", self._on_config_changed)
        self.root.protocol("WM_DELETE_WINDOW", self._close)
        self._clear_results()
        initial = self._input_path(config_path)
        if initial.is_file():
            self._refresh_config_metadata(show_error=False)
        else:
            self.status_var.set("请选择 gate.yaml 配置文件后运行评测。")

    def _input_path(self, value: str | Path) -> Path:
        path = Path(value).expanduser()
        if not path.is_absolute():
            path = self._launch_directory / path
        return path.resolve()

    def _px(self, value: int) -> int:
        return round(value * self._scale)

    def _build(self) -> None:
        self.root.title(f"promptbarrier {_package_version()} — 提示词回归门禁")
        width = max(1, min(self._px(1240), self.root.winfo_screenwidth() - self._px(54)))
        height = max(1, min(self._px(800), self.root.winfo_screenheight() - self._px(86)))
        self.root.geometry(f"{width}x{height}")
        self.root.minsize(min(width, self._px(960)), min(height, self._px(640)))
        self.root.configure(background=BACKGROUND)
        self._configure_styles()

        outer = ttk.Frame(self.root, padding=self._px(12))
        outer.pack(fill=tk.BOTH, expand=True)
        outer.columnconfigure(0, weight=1)
        outer.rowconfigure(3, weight=1)

        header = ttk.Frame(outer)
        header.grid(row=0, column=0, sticky="ew", pady=(0, self._px(8)))
        header.columnconfigure(1, weight=1)
        if self._icon_image is not None:
            factor = max(1, ceil(self._icon_image.width() / self._px(42)))
            self._header_icon = self._icon_image.subsample(factor)
            ttk.Label(header, image=self._header_icon).grid(row=0, column=0, padx=(0, self._px(10)))
        ttk.Label(header, text="PromptBarrier · 提示词回归门禁", style="Title.TLabel").grid(
            row=0, column=1, sticky="w"
        )
        ttk.Label(
            header,
            text=f"v{_package_version()}  ·  桌面评测工作台",
            style="Muted.TLabel",
        ).grid(row=0, column=2, sticky="e")

        self._build_inputs(outer)
        self._build_dashboard(outer)
        self._build_results(outer)
        self._build_footer(outer)

        self.root.bind("<F5>", lambda _event: self.run_evaluation())
        self.root.bind("<Control-Return>", lambda _event: self.run_evaluation())
        self.root.bind("<Control-o>", lambda _event: self._choose_config())
        self.root.bind("<Control-n>", lambda _event: self._new_project())
        self.root.bind("<Control-e>", lambda _event: self._export_report())

    def _configure_styles(self) -> None:
        style = ttk.Style(self.root)
        style.theme_use("clam")
        self._family = str(tkfont.nametofont("TkDefaultFont", self.root).actual("family"))
        if sys.platform == "win32":
            if "Microsoft YaHei UI" in tkfont.families(self.root):
                self._family = "Microsoft YaHei UI"
        else:
            for candidate in (
                "Noto Sans CJK SC",
                "PingFang SC",
                "Heiti SC",
                "WenQuanYi Micro Hei",
            ):
                if candidate in tkfont.families(self.root):
                    self._family = candidate
                    break

        style.configure(".", font=(self._family, 10), foreground=TEXT, background=BACKGROUND)
        style.configure("TLabel", padding=0)
        style.configure("Title.TLabel", font=(self._family, 17, "bold"))
        style.configure("Muted.TLabel", font=(self._family, 9), foreground=MUTED)
        style.configure("Panel.TFrame", background=SURFACE)
        style.configure("Panel.TLabel", background=SURFACE)
        style.configure("Muted.Panel.TLabel", background=SURFACE, foreground=MUTED)
        style.configure("Heading.Panel.TLabel", font=(self._family, 10, "bold"))
        style.configure(
            "CardTitle.Panel.TLabel",
            background=SURFACE,
            foreground=MUTED,
            font=(self._family, 9),
        )
        style.configure(
            "CardValue.Panel.TLabel",
            background=SURFACE,
            foreground=TEXT,
            font=(self._family, 16, "bold"),
        )
        style.configure(
            "CardNote.Panel.TLabel",
            background=SURFACE,
            foreground=MUTED,
            font=(self._family, 9),
        )
        style.configure("TButton", padding=(self._px(9), self._px(4)), bordercolor=BORDER)
        style.map("TButton", bordercolor=[("focus", FOCUS)])
        style.configure("Accent.TButton", foreground=SURFACE, background=ACCENT)
        style.map(
            "Accent.TButton",
            background=[("disabled", "#dce6f1"), ("active", "#104987")],
            foreground=[("disabled", MUTED)],
        )
        style.configure("TEntry", fieldbackground=SURFACE, bordercolor=BORDER)
        style.map("TEntry", bordercolor=[("focus", FOCUS)])
        style.configure("TCombobox", fieldbackground=SURFACE, bordercolor=BORDER)
        style.map("TCombobox", bordercolor=[("focus", FOCUS)])
        row_height = max(
            self._px(25),
            tkfont.Font(root=self.root, family=self._family, size=10).metrics("linespace")
            + self._px(4),
        )
        style.configure(
            "Treeview",
            background=SURFACE,
            fieldbackground=SURFACE,
            bordercolor=BORDER,
            rowheight=row_height,
        )
        style.configure(
            "Treeview.Heading",
            font=(self._family, 9, "bold"),
            background="#e8f0fa",
        )
        style.map(
            "Treeview",
            background=[("selected", ACCENT)],
            foreground=[("selected", SURFACE)],
        )
        style.configure("TPanedwindow", background=BACKGROUND, sashwidth=self._px(8))
        style.configure("Horizontal.TProgressbar", background=ACCENT, troughcolor="#dce6f1")
        for orient, sticky in (("Vertical", "ns"), ("Horizontal", "ew")):
            style_name = f"{orient}.TScrollbar"
            style.layout(
                style_name,
                [
                    (
                        f"{orient}.Scrollbar.trough",
                        {
                            "sticky": sticky,
                            "children": [(f"{orient}.Scrollbar.thumb", {"sticky": "nswe"})],
                        },
                    )
                ],
            )
            style.configure(
                style_name,
                arrowsize=self._px(10),
                gripcount=0,
                bordercolor=SURFACE,
                background=BORDER,
                troughcolor=SURFACE,
                lightcolor=BORDER,
                darkcolor=BORDER,
            )

    def _build_inputs(self, outer: ttk.Frame) -> None:
        panel = ttk.Frame(outer, padding=self._px(9), style="Panel.TFrame")
        panel.grid(row=1, column=0, sticky="ew", pady=(0, self._px(8)))
        panel.columnconfigure(1, weight=1)

        ttk.Label(panel, text="配置文件", style="Heading.Panel.TLabel").grid(
            row=0, column=0, sticky="w", padx=(0, self._px(8))
        )
        self.config_entry = ttk.Entry(panel, textvariable=self.config_var)
        self.config_entry.grid(row=0, column=1, sticky="ew")
        self.choose_button = ttk.Button(panel, text="选择 gate.yaml…", command=self._choose_config)
        self.choose_button.grid(row=0, column=2, padx=(self._px(7), 0), sticky="ew")

        actions = ttk.Frame(panel, style="Panel.TFrame")
        actions.grid(row=1, column=0, columnspan=3, sticky="ew", pady=(self._px(6), 0))
        self.new_project_button = ttk.Button(
            actions, text="新建评测项目…", command=self._new_project
        )
        self.validate_button = ttk.Button(actions, text="检查配置", command=self._validate_config)
        self.run_button = ttk.Button(
            actions, text="运行评测  F5", command=self.run_evaluation, style="Accent.TButton"
        )
        self.demo_button = ttk.Button(actions, text="运行示例", command=self._run_demo)
        self.update_baseline_button = ttk.Button(
            actions, text="更新基线…", command=self._update_baseline
        )
        self.export_button = ttk.Button(actions, text="导出报告", command=self._export_report)
        for column, button in enumerate(
            (
                self.new_project_button,
                self.validate_button,
                self.run_button,
                self.demo_button,
                self.update_baseline_button,
                self.export_button,
            )
        ):
            button.grid(row=0, column=column, padx=(0, self._px(7)), sticky="ew")

        filters = ttk.Frame(panel, style="Panel.TFrame")
        filters.grid(row=2, column=0, columnspan=3, sticky="ew", pady=(self._px(6), 0))
        ttk.Label(filters, text="端点筛选", style="Muted.Panel.TLabel").pack(
            side=tk.LEFT, padx=(0, self._px(5))
        )
        self.endpoint_combo = ttk.Combobox(
            filters,
            textvariable=self.endpoint_var,
            values=(ALL_ENDPOINTS,),
            state="readonly",
            width=22,
        )
        self.endpoint_combo.pack(side=tk.LEFT, padx=(0, self._px(14)))
        ttk.Label(filters, text="标签筛选", style="Muted.Panel.TLabel").pack(
            side=tk.LEFT, padx=(0, self._px(5))
        )
        self.tag_combo = ttk.Combobox(
            filters,
            textvariable=self.tag_var,
            values=(ALL_TAGS,),
            state="readonly",
            width=18,
        )
        self.tag_combo.pack(side=tk.LEFT, padx=(0, self._px(14)))
        ttk.Label(filters, text="导出格式", style="Muted.Panel.TLabel").pack(
            side=tk.LEFT, padx=(0, self._px(5))
        )
        self.export_format_combo = ttk.Combobox(
            filters,
            textvariable=self.export_format_var,
            values=tuple(EXPORT_FORMATS),
            state="readonly",
            width=10,
        )
        self.export_format_combo.pack(side=tk.LEFT)

        ttk.Label(panel, text="密钥检查", style="Muted.Panel.TLabel").grid(
            row=3, column=0, sticky="w", pady=(self._px(5), 0)
        )
        self.api_key_label = ttk.Label(
            panel,
            textvariable=self.api_key_var,
            style="Muted.Panel.TLabel",
        )
        self.api_key_label.grid(row=3, column=1, columnspan=2, sticky="w", pady=(self._px(5), 0))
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

    def _build_dashboard(self, outer: ttk.Frame) -> None:
        panel = ttk.Frame(outer, padding=(self._px(9), self._px(6)), style="Panel.TFrame")
        panel.grid(row=2, column=0, sticky="ew", pady=(0, self._px(8)))
        panel.columnconfigure(0, weight=1)

        header = ttk.Frame(panel, style="Panel.TFrame")
        header.grid(row=0, column=0, sticky="ew")
        header.columnconfigure(0, weight=1)
        ttk.Label(header, text="评测概览", style="Heading.Panel.TLabel").grid(
            row=0, column=0, sticky="w"
        )
        ttk.Label(
            header,
            textvariable=self.dashboard_endpoint_var,
            style="Muted.Panel.TLabel",
        ).grid(row=0, column=1, sticky="e")

        cards = ttk.Frame(panel, style="Panel.TFrame")
        cards.grid(row=1, column=0, sticky="ew", pady=(self._px(4), self._px(4)))
        for index, (key, title) in enumerate(
            (
                ("gate", "门禁状态"),
                ("pass_rate", "加权通过率"),
                ("latency", "P95 延迟"),
                ("cost", "估算总费用"),
            )
        ):
            cards.columnconfigure(index, uniform="card", weight=1)
            card = ttk.Frame(cards, style="Panel.TFrame")
            card.grid(row=0, column=index, sticky="ew", padx=(0, self._px(12)))
            card.columnconfigure(0, weight=1)
            ttk.Label(card, text=title, style="CardTitle.Panel.TLabel").grid(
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
            background="#e4edf7",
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

    def _build_results(self, outer: ttk.Frame) -> None:
        self.panes = ttk.Panedwindow(outer, orient=tk.VERTICAL)
        self.panes.grid(row=3, column=0, sticky="nsew")

        top = ttk.Panedwindow(self.panes, orient=tk.HORIZONTAL)
        self.panes.add(top, weight=4)

        cases = ttk.Frame(top, padding=self._px(8), style="Panel.TFrame")
        cases.columnconfigure(0, weight=1)
        cases.rowconfigure(1, weight=1)
        title = ttk.Frame(cases, style="Panel.TFrame")
        title.grid(row=0, column=0, sticky="ew", pady=(0, self._px(5)))
        title.columnconfigure(0, weight=1)
        ttk.Label(title, text="用例结果", style="Heading.Panel.TLabel").grid(
            row=0, column=0, sticky="w"
        )
        ttk.Label(
            title,
            text="选择用例查看逐断言与基线对比",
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
        )
        self.case_tree.grid(row=0, column=0, sticky="nsew")
        case_scroll = ttk.Scrollbar(case_box, orient=tk.VERTICAL, command=self.case_tree.yview)
        case_scroll.grid(row=0, column=1, sticky="ns")
        self.case_tree.configure(yscrollcommand=case_scroll.set)
        case_columns: tuple[tuple[str, str, int, _TreeAnchor], ...] = (
            ("status", "状态", 64, "center"),
            ("case", "用例", 170, "w"),
            ("endpoint", "端点", 120, "w"),
            ("samples", "样本", 56, "center"),
            ("latency", "延迟", 78, "e"),
            ("cost", "费用", 86, "e"),
            ("reason", "原因", 220, "w"),
        )
        for column, heading, width, anchor in case_columns:
            self.case_tree.heading(column, text=heading)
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
        ttk.Label(details, text="逐断言明细", style="Heading.Panel.TLabel").grid(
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
        )
        self.assertion_tree.grid(row=0, column=0, sticky="nsew")
        assertion_scroll = ttk.Scrollbar(
            assertion_box, orient=tk.VERTICAL, command=self.assertion_tree.yview
        )
        assertion_scroll.grid(row=0, column=1, sticky="ns")
        self.assertion_tree.configure(yscrollcommand=assertion_scroll.set)
        assertion_columns: tuple[tuple[str, str, int, _TreeAnchor], ...] = (
            ("label", "断言", 130, "w"),
            ("type", "类型", 90, "w"),
            ("status", "状态", 56, "center"),
            ("score", "得分", 52, "center"),
            ("reason", "说明", 260, "w"),
        )
        for column, heading, width, anchor in assertion_columns:
            self.assertion_tree.heading(column, text=heading)
            self.assertion_tree.column(
                column,
                width=self._px(width),
                minwidth=self._px(42),
                anchor=anchor,
                stretch=column == "reason",
            )
        for status, color in STATUS_COLORS.items():
            self.assertion_tree.tag_configure(status, foreground=color)
        ttk.Label(details, text="基线对比", style="Heading.Panel.TLabel").grid(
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
        )
        self.issue_tree.grid(row=0, column=0, sticky="nsew")
        issue_scroll = ttk.Scrollbar(issue_box, orient=tk.VERTICAL, command=self.issue_tree.yview)
        issue_scroll.grid(row=0, column=1, sticky="ns")
        self.issue_tree.configure(yscrollcommand=issue_scroll.set)
        issue_columns: tuple[tuple[str, str, int, _TreeAnchor], ...] = (
            ("level", "级别", 64, "center"),
            ("rule", "规则", 190, "w"),
            ("location", "位置", 190, "w"),
            ("message", "说明", 520, "w"),
        )
        for column, heading, width, anchor in issue_columns:
            self.issue_tree.heading(column, text=heading)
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
        self.panes.add(issues, weight=1)

    def _build_footer(self, outer: ttk.Frame) -> None:
        footer = ttk.Frame(outer)
        footer.grid(row=4, column=0, sticky="ew", pady=(self._px(8), 0))
        footer.columnconfigure(0, weight=1)
        ttk.Label(footer, textvariable=self.status_var, style="Muted.TLabel").grid(
            row=0, column=0, sticky="w"
        )
        self.progress = ttk.Progressbar(footer, mode="indeterminate", length=self._px(150))
        self.progress.grid(row=0, column=1, sticky="e")
        self.progress.grid_remove()

    def _on_config_changed(self, *_args: str) -> None:
        if self._setting_config:
            return
        self._exit_demo_mode()
        if self._metadata_after_id is not None:
            with contextlib.suppress(tk.TclError):
                self.root.after_cancel(self._metadata_after_id)
            self._metadata_after_id = None
        self._clear_results()
        self.endpoint_var.set(ALL_ENDPOINTS)
        self.tag_var.set(ALL_TAGS)
        self.api_key_var.set("未加载配置")
        self.status_var.set("配置路径已变更，点击运行评测。")
        self._metadata_after_id = self.root.after(300, self._refresh_config_metadata)
        self._refresh_actions()

    def _refresh_config_metadata(self, *, show_error: bool = False) -> None:
        self._metadata_after_id = None
        path_text = self.config_var.get().strip()
        if not path_text:
            self.settings = None
            self._update_choices(None)
            self.api_key_var.set("未加载配置")
            return
        try:
            settings = load_config(self._input_path(path_text))
        except ConfigError as exc:
            self.settings = None
            self._update_choices(None)
            self.api_key_var.set("配置无效")
            self.issue_title_var.set("门禁诊断 · 1 条")
            self._show_issue_message("错误", "配置加载", single_line(str(exc)), "error")
            if show_error:
                messagebox.showerror("配置错误", str(exc), parent=self.root)
            else:
                self.status_var.set("配置加载失败，请检查 gate.yaml。")
            self._refresh_actions()
            return
        self.settings = settings
        self._update_choices(settings)
        self._update_api_key_status(settings)
        if self.gate is None:
            self.status_var.set(
                f"配置已加载：{len(settings.endpoints)} 个端点，{len(settings.cases)} 条用例。"
            )
        self._refresh_actions()

    def _update_choices(self, settings: GateConfig | None) -> None:
        endpoints = [endpoint.name for endpoint in settings.endpoints] if settings else []
        tags = sorted({tag for case in settings.cases for tag in case.tags}) if settings else []
        endpoint_values = (ALL_ENDPOINTS, *endpoints)
        tag_values = (ALL_TAGS, *tags)
        self.endpoint_combo.configure(values=endpoint_values)
        self.tag_combo.configure(values=tag_values)
        if self.endpoint_var.get() not in endpoint_values:
            self.endpoint_var.set(ALL_ENDPOINTS)
        if self.tag_var.get() not in tag_values:
            self.tag_var.set(ALL_TAGS)

    def _update_api_key_status(self, settings: GateConfig | None) -> None:
        if settings is None:
            self.api_key_var.set("未加载配置")
            return
        statuses = api_key_statuses(settings)
        self.api_key_var.set(format_api_key_summary(statuses))
        color = "#B26A00" if any(not item.configured for item in statuses) else MUTED
        self.api_key_label.configure(foreground=color)

    def _selected_endpoint(self) -> str | None:
        value = self.endpoint_var.get()
        return None if value in {"", ALL_ENDPOINTS} else value

    def _selected_tag(self) -> str | None:
        value = self.tag_var.get()
        return None if value in {"", ALL_TAGS} else value

    def _choose_config(self) -> None:
        if self._busy:
            return
        selected = filedialog.askopenfilename(
            parent=self.root,
            title="选择 gate.yaml 配置",
            filetypes=(("YAML 配置", "*.yaml *.yml"), ("所有文件", "*.*")),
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
        self.endpoint_var.set(ALL_ENDPOINTS)
        self.tag_var.set(ALL_TAGS)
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
        self.endpoint_var.set(ALL_ENDPOINTS)
        self.tag_var.set(ALL_TAGS)
        self.controller = GuiController(self._input_path(created.config_path))
        self._refresh_config_metadata(show_error=True)
        if self.settings is not None:
            self.status_var.set(f"已创建项目并载入：{created.config_path}")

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
        messagebox.showinfo("项目已创建", "\n".join(lines), parent=self.root)

    def _clear_results(self) -> None:
        self.results = ()
        self.gate = None
        self.dashboard_data = None
        self.rows.clear()
        self.case_results.clear()
        self.case_tree.delete(*self.case_tree.get_children())
        self.assertion_tree.delete(*self.assertion_tree.get_children())
        self.issue_tree.delete(*self.issue_tree.get_children())
        for key in ("gate", "pass_rate", "latency", "cost"):
            self.dashboard_cards[key].configure(text="—")
            if key == "gate":
                self.dashboard_cards[key].configure(foreground=NOT_RUN_COLOR)
            self.dashboard_notes[key].configure(text="—")
        self.dashboard_endpoint_var.set("端点：—")
        self.summary_var.set("尚未运行评测")
        self.health_var.set("运行评测后显示通过率与断言统计")
        self.detail_title_var.set("请选择一条用例")
        self.detail_summary_var.set("运行评测后，在左侧选择用例查看逐断言明细和基线对比。")
        self.detail_reason_var.set("")
        self.issue_title_var.set("门禁诊断")
        self._set_text(self.baseline_text, "—")
        self.status_canvas.delete("all")
        self._refresh_actions()

    def _show_issue_message(self, level_label: str, rule: str, message: str, tag: str) -> None:
        self.issue_tree.delete(*self.issue_tree.get_children())
        self.issue_tree.insert(
            "",
            tk.END,
            iid="issue-placeholder",
            values=(level_label, rule, "—", message),
            tags=(tag,),
        )

    def run_evaluation(self) -> None:
        if self._busy:
            return
        path_text = self.config_var.get().strip()
        if not path_text:
            messagebox.showwarning("缺少配置", "请选择 gate.yaml 配置文件。", parent=self.root)
            return
        if self._demo_mode:
            self._exit_demo_mode()
            self._clear_results()
        controller = GuiController(self._input_path(path_text))
        endpoint_name = self._selected_endpoint()
        tag = self._selected_tag()
        self.summary_var.set("评测中…")
        self._start_work(
            partial(controller.run, endpoint_name=endpoint_name, tag=tag),
            partial(self._on_run_finished, controller),
            "正在评测端点并检查门禁…",
            "评测失败",
        )

    def _on_run_finished(self, controller: GuiController, run: GuiRun) -> None:
        self.controller = controller
        self._render_run(run.settings, run.results, run.gate)
        data = self.dashboard_data
        gate_label = data.gate_label if data is not None else "未知"
        self.status_var.set(f"评测完成：门禁{gate_label}，共 {len(run.results)} 条用例结果。")

    def _run_demo(self) -> None:
        if self._busy:
            return
        self._start_work(
            run_demo,
            self._on_demo_finished,
            "正在运行内置客服摘要示例…",
            "示例运行失败",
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

    @staticmethod
    def _demo_status_text(demo_run: DemoRun) -> str:
        labels = {
            "normal": "正常",
            "privacy-leak": "邮箱泄露",
            "recovered": "恢复",
        }
        parts: list[str] = []
        for scenario in demo_run.scenarios:
            passed = sum(result.status == "pass" for result in scenario.results)
            outcome = "通过" if scenario.gate.exit_code == 0 else "阻断"
            parts.append(
                f"{labels.get(scenario.id, scenario.title)} "
                f"{passed}/{len(scenario.results)} {outcome}"
            )
        return "示例：" + " → ".join(parts)

    def _validate_config(self) -> None:
        if self._busy:
            return
        path_text = self.config_var.get().strip()
        if not path_text:
            messagebox.showwarning("缺少配置", "请选择 gate.yaml 配置文件。", parent=self.root)
            return
        path = self._input_path(path_text)
        self._start_work(
            partial(validate_config, path),
            self._on_validation_finished,
            "正在离线检查配置…",
            "配置检查失败",
        )

    def _on_validation_finished(self, report: ValidationReport) -> None:
        rows: list[tuple[str, str, str, str, str]] = []
        for diagnostic in (*report.errors, *report.warnings):
            rows.append(
                (
                    "错误" if diagnostic.level == "error" else "告警",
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
                        "信息",
                        "环境变量",
                        f"{environment.endpoint} / {environment.variable}",
                        "已设置",
                        "info",
                    )
                )
        if report.baseline_status == "valid" and report.baseline_path is not None:
            rows.append(
                (
                    "信息",
                    "基线",
                    str(report.baseline_path),
                    "基线文件有效",
                    "info",
                )
            )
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
        else:
            self._show_issue_message("信息", "通过", "未发现配置问题。", "info")

        errors = len(report.errors)
        warnings = len(report.warnings)
        if errors:
            title = f"配置检查 · {errors} 个错误"
            if warnings:
                title += f" · {warnings} 个告警"
            self.issue_title_var.set(title)
            summary = f"配置检查未通过：{errors} 个错误"
            if warnings:
                summary += f"，{warnings} 个告警"
            self.status_var.set(summary + "，请查看诊断。")
        elif warnings:
            self.issue_title_var.set(f"配置检查 · 通过（{warnings} 个告警）")
            self.status_var.set(
                f"配置检查通过：{report.endpoints} 个端点，{report.cases} 条用例，"
                f"{warnings} 个告警。"
            )
        else:
            self.issue_title_var.set("配置检查 · 通过")
            self.status_var.set(f"配置检查通过：{report.endpoints} 个端点，{report.cases} 条用例。")
        self._refresh_actions()

    def _exit_demo_mode(self) -> None:
        if not self._demo_mode and self.demo_run is None:
            return
        self._demo_mode = False
        self.demo_run = None
        self._refresh_actions()

    def _render_run(
        self,
        settings: GateConfig,
        results: Sequence[CaseResult],
        gate: GateResult,
    ) -> None:
        self.settings = settings
        self.results = tuple(results)
        self.gate = gate
        self._update_choices(settings)
        self._update_api_key_status(settings)

        data = build_dashboard(results, gate, endpoint_name=self._selected_endpoint())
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
        self.dashboard_endpoint_var.set(
            f"展示端点：{data.endpoint}" if data.endpoint is not None else "端点：—"
        )
        counts = data.status_counts
        self.summary_var.set(
            f"通过 {counts['pass']} · 不稳定 {counts['flaky']} · "
            f"失败 {counts['fail']} · 错误 {counts['error']}"
        )
        health = (
            f"用例 {data.total_cases} · 断言 {data.passed_assertions}/{data.total_assertions} 通过"
        )
        if data.failed_assertions or data.errored_assertions:
            health += f"（失败 {data.failed_assertions} · 错误 {data.errored_assertions}）"
        if data.cases_digest_changed:
            health += " · 用例指纹已变化"
        self.health_var.set(health)
        self._draw_status_bar(data)

        self.case_tree.delete(*self.case_tree.get_children())
        self.rows.clear()
        self.case_results.clear()
        rows = build_case_rows(results, settings)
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

        issues = build_gate_issues(gate)
        self.issue_tree.delete(*self.issue_tree.get_children())
        self.issue_title_var.set(f"门禁诊断 · {len(issues)} 条")
        if issues:
            for index, issue in enumerate(issues):
                self.issue_tree.insert(
                    "",
                    tk.END,
                    iid=f"issue-{index}",
                    values=(issue.level_label, issue.rule, issue.location, issue.message),
                    tags=(issue.level,),
                )
        elif gate.exit_code in {2, 3}:
            self.issue_title_var.set("门禁诊断 · 1 条")
            self._show_issue_message(
                "错误", "评测执行", "评测未完成，请查看用例结果中的错误原因。", "error"
            )
        elif gate.exit_code == 1:
            self.issue_title_var.set("门禁诊断 · 1 条")
            self._show_issue_message(
                "阻断", "门禁阈值", "门禁未通过，请查看用例结果与阈值配置。", "fail"
            )
        else:
            self._show_issue_message("信息", "无", "未发现门禁告警或阻断项。", "info")
        self._refresh_actions()

    @staticmethod
    def _delta_note(text: str, baseline_available: bool) -> str:
        return text if baseline_available else "无基线对比"

    def _on_case_select(self, _event: object | None = None) -> None:
        selection = self.case_tree.selection()
        if not selection:
            self.assertion_tree.delete(*self.assertion_tree.get_children())
            self.detail_title_var.set("请选择一条用例")
            self.detail_summary_var.set("运行评测后，在左侧选择用例查看逐断言明细和基线对比。")
            self.detail_reason_var.set("")
            self._set_text(self.baseline_text, "—")
            return
        iid = selection[0]
        row = self.rows.get(iid)
        result = self.case_results.get(iid)
        if row is None or result is None:
            return
        detail = build_case_detail(result, self.gate, cost_usd=row.cost_usd)
        self.detail_title_var.set(detail.title)
        summary = detail.summary
        if row.cost_usd is None:
            summary += " · 费用 未知"
        self.detail_summary_var.set(summary)
        meta = [f"权重 {row.weight}"]
        if row.tags:
            meta.append("标签 " + "、".join(row.tags))
        lines = [" · ".join(meta)]
        if row.description:
            lines.append(f"说明：{row.description}")
        if row.reason:
            lines.append(f"原因：{row.reason}")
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

    def _draw_status_bar(self, data: DashboardData | None) -> None:
        canvas = self.status_canvas
        canvas.delete("all")
        if data is None or data.total_cases <= 0:
            return
        width = max(canvas.winfo_width(), 1)
        height = self._px(7)
        cumulative = 0
        for _status, _label, count, color in status_segments(data.status_counts):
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
            messagebox.showwarning("缺少配置", "请选择 gate.yaml 配置文件。", parent=self.root)
            return
        controller = GuiController(self._input_path(path_text))
        try:
            target = controller.baseline_target_path()
        except ConfigError as exc:
            messagebox.showerror("配置错误", str(exc), parent=self.root)
            return
        prompt = (
            "将完整评测所有端点和用例，并在执行无错误时覆盖基线文件：\n"
            f"{target}\n\n"
            "请填写本次更新基线的原因（必填）："
        )
        reason = simpledialog.askstring("更新基线", prompt, parent=self.root)
        if reason is None:
            return
        cleaned = reason.strip()
        if not cleaned:
            messagebox.showwarning("缺少原因", "请填写更新基线的原因。", parent=self.root)
            return
        self._start_work(
            partial(controller.update_baseline, cleaned),
            partial(self._on_baseline_updated, controller),
            "正在全量评测并更新基线…",
            "更新基线失败",
        )

    def _on_baseline_updated(
        self, controller: GuiController, outcome: BaselineUpdateOutcome
    ) -> None:
        self.controller = controller
        self._render_run(outcome.settings, outcome.results, outcome.gate)
        if outcome.written:
            message = f"基线已写入\n{outcome.target}\n\n原因：{outcome.reason}"
            if outcome.exit_code != 0:
                label = GATE_STATUS_LABELS.get(outcome.exit_code, f"退出码 {outcome.exit_code}")
                message += f"\n\n当前门禁状态：{label}"
            messagebox.showinfo("基线已更新", message, parent=self.root)
            self.status_var.set(f"基线已更新：{outcome.target}")
        else:
            messagebox.showwarning(
                "基线未写入",
                f"评测存在执行错误（退出码 {outcome.exit_code}），已保留原基线。\n"
                "请查看用例结果与门禁诊断。",
                parent=self.root,
            )
            self.status_var.set("评测存在执行错误，基线未写入。")

    def _export_report(self) -> None:
        if self._busy:
            return
        if self.gate is None or not self.results:
            messagebox.showwarning(
                "没有可导出的结果", "请先运行评测，再导出报告。", parent=self.root
            )
            return
        label = self.export_format_var.get()
        if label not in EXPORT_FORMATS:
            label = "Markdown"
        output_format, extension, initialfile = EXPORT_FORMATS[label]
        path = filedialog.asksaveasfilename(
            parent=self.root,
            title=f"导出 {label} 报告",
            defaultextension=extension,
            initialfile=initialfile,
            filetypes=((f"{label} 报告", f"*{extension}"), ("所有文件", "*.*")),
        )
        if not path:
            return
        try:
            report = self.controller.render_report(output_format)
            replace_text(Path(path), report)
        except (ConfigError, OSError) as exc:
            messagebox.showerror("导出失败", str(exc), parent=self.root)
            return
        messagebox.showinfo("导出完成", f"{label} 报告已写入\n{path}", parent=self.root)
        self.status_var.set(f"已导出 {label} 报告：{path}")

    def _start_work(
        self,
        work: Callable[[], _Result],
        on_success: Callable[[_Result], None],
        status: str,
        failure_title: str,
    ) -> None:
        if self._busy:
            return
        self._set_busy(True)
        self.status_var.set(status)
        future: Future[_Result] = Future()
        try:
            Thread(target=_run_work, args=(work, future), daemon=True).start()
        except RuntimeError as exc:
            future.set_exception(exc)
        self._poll_id = self.root.after(40, self._poll_work, future, on_success, failure_title)

    def _poll_work(
        self,
        future: Future[_Result],
        on_success: Callable[[_Result], None],
        failure_title: str,
    ) -> None:
        if self._closed:
            self._poll_id = None
            return
        if not future.done():
            self._poll_id = self.root.after(40, self._poll_work, future, on_success, failure_title)
            return
        self._poll_id = None
        self._set_busy(False)
        try:
            result = future.result()
        except Exception as exc:
            self.status_var.set(f"{failure_title}：{exc}")
            messagebox.showerror(failure_title, str(exc), parent=self.root)
            self._refresh_actions()
        else:
            on_success(result)

    def _set_busy(self, busy: bool) -> None:
        self._busy = busy
        for control in self._controls:
            control.state(["disabled" if busy else "!disabled"])
        if busy:
            self.progress.grid()
            self.progress.start(25)
        else:
            self.progress.stop()
            self.progress.grid_remove()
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
            return
        for button in (
            self.choose_button,
            self.new_project_button,
            self.validate_button,
            self.run_button,
            self.demo_button,
        ):
            button.state(["!disabled"])
        can_export = self.gate is not None and bool(self.results)
        self.export_button.state(["!disabled" if can_export else "disabled"])
        self.update_baseline_button.state(["disabled" if self._demo_mode else "!disabled"])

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
        PromptBarrierApp(root, config_path=config_path)
        root.mainloop()
    finally:
        with contextlib.suppress(tk.TclError):
            root.destroy()
    return 0
