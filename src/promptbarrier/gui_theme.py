"""Design tokens and ttk style configuration shared by all desktop windows."""

from __future__ import annotations

import sys
from dataclasses import dataclass
from math import ceil
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import tkinter as tk


@dataclass(frozen=True)
class GuiTokens:
    """Stable visual contract for the PromptBarrier desktop workbench."""

    bg: str = "#edf2f8"
    surface: str = "#ffffff"
    text: str = "#172b44"
    muted: str = "#475a71"
    border: str = "#c9d6e6"
    accent: str = "#1558a7"
    accent_active: str = "#104987"
    accent_disabled: str = "#dce6f1"
    focus: str = "#2876cf"
    baseline_bg: str = "#f6f9fc"
    subtle_bg: str = "#e4edf7"
    table_header_bg: str = "#e8f0fa"
    pass_color: str = "#16794C"
    fail_color: str = "#C0392B"
    warn_color: str = "#B26A00"
    error_color: str = "#6F42C1"
    not_run_color: str = "#52697A"


@dataclass(frozen=True)
class SpacingTokens:
    xs: int = 4
    sm: int = 8
    md: int = 12
    lg: int = 16
    xl: int = 20


@dataclass(frozen=True)
class FontTokens:
    small: int = 9
    body: int = 10
    heading: int = 10
    card_value: int = 16
    title: int = 17


TOKENS = GuiTokens()
SPACING = SpacingTokens()
FONT_SIZES = FontTokens()

STATUS_COLORS = {
    "pass": TOKENS.pass_color,
    "flaky": TOKENS.warn_color,
    "fail": TOKENS.fail_color,
    "error": TOKENS.error_color,
}
GATE_STATUS_COLORS = {
    0: TOKENS.pass_color,
    1: TOKENS.fail_color,
    2: TOKENS.warn_color,
    3: TOKENS.error_color,
}
NOT_RUN_COLOR = TOKENS.not_run_color

_WINDOWS_FAMILY = "Microsoft YaHei UI"
_OTHER_FAMILIES = (
    "Noto Sans CJK SC",
    "PingFang SC",
    "Heiti SC",
    "WenQuanYi Micro Hei",
)
_CORE_FAMILIES = frozenset({"", "fixed"})
_FONT_SUPPORT_ERROR = (
    "当前 Python 的 Tk 仅提供核心字体 fixed，无法通过 Xft/fontconfig 加载系统字体，"
    "中文界面无法显示。"
    "请安装带 Xft 的系统 Tk 并使用链接它的 Python（Debian/Ubuntu: "
    "sudo apt install python3-tk libtk8.6 fonts-noto-cjk，然后 "
    "uv venv --python /usr/bin/python3.11）。"
)


def font_families(root: tk.Misc) -> set[str]:
    """Return the font families that Tk exposes for the given root."""
    from tkinter import font as tkfont

    return {str(name) for name in tkfont.families(root)}


def ensure_gui_font_support(root: tk.Misc) -> None:
    """Raise a clear error when Tk cannot load system fonts beyond core `fixed`."""
    if font_families(root) <= _CORE_FAMILIES:
        raise RuntimeError(_FONT_SUPPORT_ERROR)


def resolve_font_family(root: tk.Misc) -> str:
    """Pick a readable UI font while keeping the Tk default as fallback."""
    from tkinter import font as tkfont

    default = str(tkfont.nametofont("TkDefaultFont", root).actual("family"))
    families = set(tkfont.families(root))
    if sys.platform == "win32":
        return _WINDOWS_FAMILY if _WINDOWS_FAMILY in families else default
    for candidate in _OTHER_FAMILIES:
        if candidate in families:
            return candidate
    return default


class GuiTheme:
    """Resolve DPI scale and apply the shared ttk style contract to a root window."""

    def __init__(self, root: tk.Misc, tokens: GuiTokens = TOKENS) -> None:
        self.root = root
        self.tokens = tokens
        self.scale = max(1.0, root.winfo_fpixels("1i") / 96)
        self.family = resolve_font_family(root)

    def px(self, value: int) -> int:
        return round(value * self.scale)

    def apply(self) -> None:
        from tkinter import font as tkfont
        from tkinter import ttk

        style = ttk.Style(self.root)
        style.theme_use("clam")
        tokens = self.tokens
        family = self.family
        style.configure(
            ".",
            font=(family, FONT_SIZES.body),
            foreground=tokens.text,
            background=tokens.bg,
        )
        style.configure("TLabel", padding=0)
        style.configure("Title.TLabel", font=(family, FONT_SIZES.title, "bold"))
        style.configure("Muted.TLabel", font=(family, FONT_SIZES.small), foreground=tokens.muted)
        style.configure("Panel.TFrame", background=tokens.surface)
        style.configure("Panel.TLabel", background=tokens.surface)
        style.configure("Muted.Panel.TLabel", background=tokens.surface, foreground=tokens.muted)
        style.configure("Heading.Panel.TLabel", font=(family, FONT_SIZES.heading, "bold"))
        style.configure(
            "CardTitle.Panel.TLabel",
            background=tokens.surface,
            foreground=tokens.muted,
            font=(family, FONT_SIZES.small),
        )
        style.configure(
            "CardValue.Panel.TLabel",
            background=tokens.surface,
            foreground=tokens.text,
            font=(family, FONT_SIZES.card_value, "bold"),
        )
        style.configure(
            "CardNote.Panel.TLabel",
            background=tokens.surface,
            foreground=tokens.muted,
            font=(family, FONT_SIZES.small),
        )
        style.configure(
            "TButton",
            padding=(self.px(9), self.px(4)),
            bordercolor=tokens.border,
        )
        style.map("TButton", bordercolor=[("focus", tokens.focus)])
        style.configure(
            "Accent.TButton",
            foreground=tokens.surface,
            background=tokens.accent,
        )
        style.map(
            "Accent.TButton",
            background=[
                ("disabled", tokens.accent_disabled),
                ("active", tokens.accent_active),
            ],
            foreground=[("disabled", tokens.muted)],
        )
        style.configure(
            "Ghost.TButton",
            foreground=tokens.muted,
            background=tokens.surface,
        )
        style.configure("TEntry", fieldbackground=tokens.surface, bordercolor=tokens.border)
        style.map("TEntry", bordercolor=[("focus", tokens.focus)])
        style.configure("TCombobox", fieldbackground=tokens.surface, bordercolor=tokens.border)
        style.map("TCombobox", bordercolor=[("focus", tokens.focus)])
        row_height = max(
            self.px(25),
            tkfont.Font(root=self.root, family=family, size=FONT_SIZES.body).metrics("linespace")
            + self.px(4),
        )
        style.configure(
            "Treeview",
            background=tokens.surface,
            fieldbackground=tokens.surface,
            bordercolor=tokens.border,
            rowheight=row_height,
        )
        style.configure(
            "Treeview.Heading",
            font=(family, FONT_SIZES.small, "bold"),
            background=tokens.table_header_bg,
        )
        style.map(
            "Treeview",
            background=[("selected", tokens.accent)],
            foreground=[("selected", tokens.surface)],
        )
        style.configure(
            "TPanedwindow",
            background=tokens.bg,
            sashwidth=self.px(8),
        )
        style.configure(
            "Horizontal.TProgressbar",
            background=tokens.accent,
            troughcolor=tokens.accent_disabled,
        )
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
                arrowsize=self.px(10),
                gripcount=0,
                bordercolor=tokens.surface,
                background=tokens.border,
                troughcolor=tokens.surface,
                lightcolor=tokens.border,
                darkcolor=tokens.border,
            )

    def padx(self, value: int = 12) -> int:
        return self.px(value)

    def icon_subsample_factor(self, image: tk.PhotoImage, target: int = 42) -> int:
        return max(1, ceil(image.width() / self.px(target)))
