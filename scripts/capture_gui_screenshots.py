"""Capture desktop GUI screenshots for release archives on supported platforms."""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import os
import platform
import shutil
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import tkinter as tk

    from promptbarrier.gui import PromptBarrierApp

ROOT = Path(__file__).resolve().parents[1]
SYSTEM_TARGETS = {"Windows": "windows", "Linux": "linux", "Darwin": "macos"}
ARCHITECTURE_TARGETS = {"x86_64": "x64", "amd64": "x64", "arm64": "arm64", "aarch64": "arm64"}


def _target() -> str:
    system = SYSTEM_TARGETS.get(platform.system())
    architecture = ARCHITECTURE_TARGETS.get(platform.machine().lower())
    if system is None or architecture is None:
        raise RuntimeError(f"unsupported platform: {platform.system()} {platform.machine()}")
    return f"{system}-{architecture}"


def _run_checked(command: list[str], timeout: int = 60) -> None:
    result = subprocess.run(
        command,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
        timeout=timeout,
    )
    if result.returncode != 0:
        detail = (result.stderr or result.stdout).strip()
        raise RuntimeError(f"capture command failed ({result.returncode}): {detail}")


def _capture_windows(region: tuple[int, int, int, int], output: Path) -> None:
    x, y, width, height = region
    escaped = str(output).replace("'", "''")
    script = (
        "Add-Type -AssemblyName System.Drawing; "
        "Add-Type -TypeDefinition 'using System.Runtime.InteropServices; "
        'public class Native { [DllImport("user32.dll")] '
        "public static extern bool SetProcessDPIAware(); }'; "
        "[Native]::SetProcessDPIAware() | Out-Null; "
        f"$bitmap = New-Object System.Drawing.Bitmap({width}, {height}); "
        "$graphics = [System.Drawing.Graphics]::FromImage($bitmap); "
        f"$graphics.CopyFromScreen({x}, {y}, 0, 0, $bitmap.Size); "
        f"$bitmap.Save('{escaped}', [System.Drawing.Imaging.ImageFormat]::Png); "
        "$graphics.Dispose(); $bitmap.Dispose()"
    )
    _run_checked(
        ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
        timeout=60,
    )


def _capture_macos(region: tuple[int, int, int, int], output: Path) -> None:
    x, y, width, height = region
    _run_checked(
        ["screencapture", "-x", "-R", f"{x},{y},{width},{height}", str(output)],
        timeout=60,
    )


def _capture_linux(region: tuple[int, int, int, int], output: Path) -> None:
    x, y, width, height = region
    full = output.with_suffix(".full.png")
    try:
        _run_checked(["import", "-window", "root", str(full)], timeout=60)
        _run_checked(
            [
                "convert",
                str(full),
                "-crop",
                f"{width}x{height}+{x}+{y}",
                "+repage",
                str(output),
            ],
            timeout=60,
        )
    finally:
        full.unlink(missing_ok=True)


def _capture_region(root: tk.Tk, output: Path) -> tuple[int, int, int, int]:
    root.update_idletasks()
    root.update()
    time.sleep(0.4)
    root.update()
    x = root.winfo_rootx()
    y = root.winfo_rooty()
    width = root.winfo_width()
    height = root.winfo_height()
    system = platform.system()
    if system == "Windows":
        _capture_windows((x, y, width, height), output)
    elif system == "Darwin":
        _capture_macos((x, y, width, height), output)
    else:
        _capture_linux((x, y, width, height), output)
    if not output.is_file():
        raise RuntimeError(f"screenshot was not written: {output}")
    return (x, y, width, height)


def _wait_for_demo(root: tk.Tk, app: PromptBarrierApp, timeout: float = 120.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        root.update()
        if not app._busy and app.gate is not None and app.demo_run is not None:
            return
        time.sleep(0.05)
    raise RuntimeError("timed out waiting for the built-in demo")


def _select_failed_case(root: tk.Tk, app: PromptBarrierApp) -> None:
    children = app.case_tree.get_children()
    if not children:
        raise RuntimeError("demo produced no case rows")
    failed = next(
        (
            iid
            for iid in children
            if app.rows.get(iid) is not None and app.rows[iid].status == "fail"
        ),
        children[0],
    )
    app.case_tree.selection_set(failed)
    app.case_tree.focus(failed)
    app.case_tree.see(failed)
    app._on_case_select()
    root.update()


def _apply_language(root: tk.Tk, app: PromptBarrierApp, language: str) -> None:
    app.language_var.set("English" if language == "en" else "中文")
    root.update()
    if app.language != language:
        raise RuntimeError(f"language did not switch to {language!r}")
    _select_failed_case(root, app)


def _png_dimensions(path: Path) -> tuple[int, int]:
    data = path.read_bytes()[:24]
    if len(data) < 24 or data[:8] != b"\x89PNG\r\n\x1a\n":
        raise RuntimeError(f"not a PNG file: {path}")
    width = int.from_bytes(data[16:20], "big")
    height = int.from_bytes(data[20:24], "big")
    return width, height


def _source_info(tag: str) -> dict[str, object]:
    info: dict[str, object] = {"release_tag": tag}
    git = shutil.which("git")
    if git is None or not (ROOT / ".git").exists():
        return info
    try:
        commit = subprocess.run(
            [git, "rev-parse", "HEAD"],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=False,
            timeout=20,
        )
        if commit.returncode == 0:
            info["commit"] = commit.stdout.strip()
        diff = subprocess.run(
            [git, "diff", "--quiet", tag, "HEAD", "--", "src/promptbarrier"],
            cwd=ROOT,
            capture_output=True,
            check=False,
            timeout=20,
        )
        if diff.returncode in (0, 1):
            info["matches_release_tag"] = diff.returncode == 0
    except (OSError, subprocess.SubprocessError):
        pass
    return info


def _display_server() -> bool:
    if platform.system() in {"Windows", "Darwin"}:
        return True
    return bool(os.environ.get("DISPLAY"))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--target", required=True, help="runner platform and architecture")
    parser.add_argument("--output", type=Path, required=True, help="directory for screenshots")
    parser.add_argument("--config", type=Path, default=ROOT / "examples" / "gate.yaml")
    parser.add_argument("--tag", default="v0.9.2", help="release tag used to compare source")
    args = parser.parse_args()

    actual = _target()
    if args.target != actual:
        parser.error(f"runner platform {actual} does not match {args.target}")
    if not _display_server():
        parser.error("no display server available; run under xvfb-run on Linux")

    from importlib.metadata import version as installed_version
    from tkinter import Tk

    from promptbarrier import gui

    output_dir = args.output.resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    config_path = args.config.resolve()
    if not config_path.is_file():
        raise RuntimeError(f"missing example configuration: {config_path}")

    gui._enable_high_dpi()
    root = Tk()
    tk_version = str(root.tk.call("info", "patchlevel"))
    screenshots: list[dict[str, object]] = []
    try:
        app = gui.PromptBarrierApp(root, config_path=config_path)
        width = max(1, min(app._px(1280), root.winfo_screenwidth() - app._px(54)))
        height = max(1, min(app._px(820), root.winfo_screenheight() - app._px(86)))
        root.geometry(f"{width}x{height}+40+40")
        root.update_idletasks()
        root.update()
        root.lift()
        root.attributes("-topmost", True)
        root.update()
        time.sleep(0.3)
        root.update()

        def capture(state: str, language: str) -> None:
            filename = f"{args.target}-{language}-{state}.png"
            path = output_dir / filename
            region = _capture_region(root, path)
            pixel_width, pixel_height = _png_dimensions(path)
            if pixel_width < width or pixel_height < height:
                raise RuntimeError(
                    f"unexpected screenshot size {pixel_width}x{pixel_height} "
                    f"for window {width}x{height}"
                )
            if path.stat().st_size < 20_000:
                raise RuntimeError(f"screenshot looks empty: {path}")
            screenshots.append(
                {
                    "file": filename,
                    "state": state,
                    "language": language,
                    "window_width": width,
                    "window_height": height,
                    "pixel_width": pixel_width,
                    "pixel_height": pixel_height,
                    "region": list(region),
                    "bytes": path.stat().st_size,
                    "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                }
            )
            print(
                f"captured {filename} ({pixel_width}x{pixel_height}, {path.stat().st_size} bytes)"
            )

        capture("guide", "zh")

        app._run_demo()
        _wait_for_demo(root, app)
        _select_failed_case(root, app)
        capture("demo", "zh")

        _apply_language(root, app, "en")
        capture("demo", "en")
        app._close()
    finally:
        with contextlib.suppress(Exception):
            root.destroy()

    manifest = {
        "schema": "promptbarrier.gui-screenshots/v1",
        "captured_at": datetime.now(UTC).replace(microsecond=0).isoformat(),
        "app_version": installed_version("promptbarrier"),
        "target": args.target,
        "platform": platform.platform(),
        "machine": platform.machine(),
        "python": platform.python_version(),
        "tk_version": tk_version,
        "source": _source_info(args.tag),
        "screenshots": screenshots,
    }
    (output_dir / "capture-manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(f"manifest written to {output_dir / 'capture-manifest.json'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
