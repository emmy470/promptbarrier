from __future__ import annotations

import contextlib
import re
import sys
import tkinter as tk
from collections.abc import Iterator
from pathlib import Path
from tkinter import ttk
from unittest import mock

import pytest

from promptbarrier import gui, gui_dashboard, gui_project
from promptbarrier.gui_theme import FONT_SIZES, SPACING, TOKENS, GuiTheme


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


def test_theme_tokens_are_the_single_contract() -> None:
    assert TOKENS.bg == "#edf2f8"
    assert TOKENS.surface == "#ffffff"
    assert TOKENS.text == "#172b44"
    assert TOKENS.muted == "#475a71"
    assert TOKENS.border == "#c9d6e6"
    assert TOKENS.accent == "#1558a7"
    assert TOKENS.focus == "#2876cf"
    assert TOKENS.pass_color == "#16794C"
    assert TOKENS.fail_color == "#C0392B"
    assert TOKENS.warn_color == "#B26A00"
    assert TOKENS.error_color == "#6F42C1"
    assert TOKENS.bg == gui.BACKGROUND
    assert TOKENS.surface == gui.SURFACE
    assert TOKENS.accent == gui.ACCENT
    assert TOKENS.pass_color == gui_project._STATUS_OK
    assert TOKENS.fail_color == gui_project._STATUS_ERROR
    assert gui_dashboard.STATUS_COLORS["pass"] == TOKENS.pass_color
    assert gui_dashboard.GATE_STATUS_COLORS[1] == TOKENS.fail_color
    assert TOKENS.not_run_color == gui_dashboard.NOT_RUN_COLOR
    assert SPACING.xs < SPACING.sm < SPACING.md < SPACING.lg < SPACING.xl
    assert FONT_SIZES.small < FONT_SIZES.title


def test_raw_colors_are_confined_to_theme_module() -> None:
    source_root = Path(gui.__file__).resolve().parent
    pattern = re.compile(r"#[0-9a-fA-F]{6}")
    modules = ("gui.py", "gui_dashboard.py", "gui_model.py", "gui_project.py")
    for module in modules:
        text = (source_root / module).read_text(encoding="utf-8")
        assert not pattern.findall(text), f"raw color in {module}"
    theme_text = (source_root / "gui_theme.py").read_text(encoding="utf-8")
    assert len(set(pattern.findall(theme_text))) >= 12


def test_theme_dpi_scale_and_ttk_style_contract(tk_root: tk.Tk) -> None:
    theme = GuiTheme(tk_root)
    assert theme.scale >= 1.0
    assert theme.px(10) == round(10 * theme.scale)
    app = gui.PromptBarrierApp(tk_root, config_path="missing.yaml")
    style = ttk.Style(tk_root)
    assert style.theme_use() == "clam"
    assert style.lookup("Treeview", "background") == TOKENS.surface
    assert style.lookup("Treeview.Heading", "background") == TOKENS.table_header_bg
    assert style.lookup("Accent.TButton", "background") == TOKENS.accent
    assert style.lookup("Horizontal.TProgressbar", "background") == TOKENS.accent
    assert style.lookup("TFrame", "background") == TOKENS.bg
    assert int(str(style.lookup("Treeview", "rowheight"))) >= 25
    assert app._px(12) == theme.px(12)


def test_bilingual_dashboard_labels_and_formatting() -> None:
    from promptbarrier.gui_dashboard import gate_status_label, status_label, status_segments

    assert status_label("zh", "flaky") == "不稳定"
    assert status_label("en", "flaky") == "Flaky"
    assert gate_status_label("en", 1) == "Blocked"
    segments = status_segments({"pass": 2, "fail": 1}, language="en")
    assert segments[0][1] == "Pass"
    assert segments[2][1] == "Fail"


def test_ensure_gui_font_support_rejects_core_only_fonts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from promptbarrier import gui_theme

    root = mock.Mock()
    monkeypatch.setattr(gui_theme, "font_families", lambda _root: {"fixed", ""})
    with pytest.raises(RuntimeError, match="Xft"):
        gui_theme.ensure_gui_font_support(root)

    monkeypatch.setattr(gui_theme, "font_families", lambda _root: {"fixed", "Noto Sans CJK SC"})
    gui_theme.ensure_gui_font_support(root)


@pytest.mark.skipif(sys.platform != "linux", reason="Linux Xft Tk font stack test")
def test_linux_tk_exposes_xft_fonts(tk_root: tk.Tk) -> None:
    from tkinter import font as tkfont

    from promptbarrier.gui_theme import resolve_font_family

    families = set(tkfont.families(tk_root))
    assert families - {"", "fixed"}, (
        "Tk only exposes the core `fixed` font; install python3-tk/libtk8.6 "
        "so Tk uses Xft/fontconfig"
    )
    family = resolve_font_family(tk_root)
    assert family != "fixed"
    has_cjk_family = any(
        any(key in name for key in ("CJK", "WenQuanYi", "PingFang", "Hei")) for name in families
    )
    if has_cjk_family:
        font = tkfont.Font(root=tk_root, family=family, size=12)
        assert font.measure("中文测试") >= 24
