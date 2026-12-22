"""Standalone desktop entry point and startup diagnostics."""

from __future__ import annotations

import argparse
import contextlib
import ctypes
import os
import sys
import traceback
from collections.abc import Sequence
from importlib.metadata import version as installed_version
from pathlib import Path
from typing import TextIO


def _write_line(stream: TextIO | None, text: str) -> None:
    if stream is None:
        return
    try:
        print(text, file=stream)
    except UnicodeEncodeError:
        encoding = getattr(stream, "encoding", None) or "utf-8"
        safe_text = text.encode(encoding, errors="replace").decode(encoding, errors="replace")
        with contextlib.suppress(OSError, UnicodeEncodeError):
            print(safe_text, file=stream)
    except OSError:
        pass


def _startup_log_path() -> Path:
    if sys.platform == "win32":
        base = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
    else:
        base = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local" / "state")
    return base / "promptbarrier" / "startup-error.log"


def _write_startup_log(error: Exception) -> Path | None:
    try:
        log = _startup_log_path()
        log.parent.mkdir(parents=True, exist_ok=True)
        log.write_text("".join(traceback.format_exception(error)), encoding="utf-8")
    except (OSError, RuntimeError):
        return None
    return log


def _show_message_box(message: str) -> None:
    if sys.platform != "win32":
        return
    with contextlib.suppress(AttributeError, OSError):
        ctypes.windll.user32.MessageBoxW(None, message, "PromptBarrier", 0x10)


def _show_startup_error(error: Exception, *, check_runtime: bool) -> int:
    message = f"无法启动 PromptBarrier 图形界面：\n{error}"
    if (log := _write_startup_log(error)) is not None:
        message += f"\n\n诊断日志：{log}"
    _write_line(sys.stderr, message)
    if sys.platform == "win32" and not check_runtime:
        _show_message_box(message)
    return 2


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="promptbarrier-gui",
        description="PromptBarrier 桌面图形界面",
    )
    parser.add_argument("--version", action="store_true", help="显示版本号并退出")
    parser.add_argument("--config", default="gate.yaml", help="YAML 用例配置文件")
    parser.add_argument("--check-runtime", action="store_true", help="检查 Tkinter 图形环境")
    parser.add_argument("--self-test", action="store_true", help="运行本地桌面流程自检")
    args = parser.parse_args(argv)

    try:
        if args.version:
            _write_line(sys.stdout, f"promptbarrier {installed_version('promptbarrier')}")
            return 0
        if args.self_test:
            from promptbarrier.desktop_selftest import run_gui_self_test

            run_gui_self_test()
            _write_line(sys.stdout, "桌面流程自检通过")
            return 0

        from promptbarrier.gui import gui_runtime_check, run_gui

        if args.check_runtime:
            runtime_version = gui_runtime_check()
            _write_line(sys.stdout, f"Tkinter {runtime_version} 可用")
            return 0
        return run_gui(args.config)
    except Exception as exc:
        return _show_startup_error(exc, check_runtime=args.check_runtime or args.self_test)


if __name__ == "__main__":
    raise SystemExit(main())
