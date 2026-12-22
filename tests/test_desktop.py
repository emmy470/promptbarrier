from __future__ import annotations

import io
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import pytest

from promptbarrier import desktop


def test_version_and_runtime_dispatch(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(desktop, "installed_version", lambda _name: "9.9.9")
    assert desktop.main(["--version"]) == 0
    assert capsys.readouterr().out.strip() == "promptbarrier 9.9.9"

    monkeypatch.setattr(desktop.sys, "stdout", None)
    assert desktop.main(["--version"]) == 0


def test_direct_launch_and_runtime_mode(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    fake_gui = SimpleNamespace(
        run_gui=mock.Mock(return_value=0),
        gui_runtime_check=mock.Mock(return_value="8.6.12"),
    )
    with mock.patch.dict(sys.modules, {"promptbarrier.gui": fake_gui}):
        assert desktop.main(["--config", "sample.yaml"]) == 0
        fake_gui.run_gui.assert_called_once_with("sample.yaml")
        assert desktop.main(["--check-runtime"]) == 0
        fake_gui.gui_runtime_check.assert_called_once_with()
        assert "Tkinter 8.6.12 可用" in capsys.readouterr().out

        monkeypatch.setattr(desktop.sys, "stdout", None)
        assert desktop.main(["--check-runtime"]) == 0


def test_output_falls_back_on_non_utf8_streams(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    monkeypatch.setattr(desktop, "installed_version", lambda _name: "9.9.9")
    stdout = io.TextIOWrapper(io.BytesIO(), encoding="ascii", errors="strict")
    stderr = io.TextIOWrapper(io.BytesIO(), encoding="ascii", errors="strict")
    fake_gui = SimpleNamespace(
        run_gui=mock.Mock(return_value=0),
        gui_runtime_check=mock.Mock(return_value="8.6.12"),
    )
    with mock.patch.dict(sys.modules, {"promptbarrier.gui": fake_gui}):
        monkeypatch.setattr(desktop.sys, "stdout", stdout)
        monkeypatch.setattr(desktop.sys, "stderr", stderr)
        assert desktop.main(["--version"]) == 0
        assert desktop.main(["--check-runtime"]) == 0
        assert desktop._show_startup_error(RuntimeError("synthetic"), check_runtime=True) == 2

    stdout.flush()
    stderr.flush()
    assert b"Tkinter 8.6.12" in stdout.buffer.getvalue()
    assert b"PromptBarrier" in stderr.buffer.getvalue()


def test_self_test_mode_dispatches_without_opening_gui(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    fake_selftest = SimpleNamespace(run_gui_self_test=mock.Mock())
    with mock.patch.dict(sys.modules, {"promptbarrier.desktop_selftest": fake_selftest}):
        assert desktop.main(["--self-test"]) == 0
        fake_selftest.run_gui_self_test.assert_called_once_with()
        assert "桌面流程自检通过" in capsys.readouterr().out

        monkeypatch.setattr(desktop.sys, "stdout", None)
        assert desktop.main(["--self-test"]) == 0
        assert fake_selftest.run_gui_self_test.call_count == 2


def test_failure_is_logged_even_without_standard_streams(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    fake_gui = SimpleNamespace(
        gui_runtime_check=mock.Mock(side_effect=RuntimeError("synthetic startup error")),
        run_gui=mock.Mock(),
    )
    with (
        mock.patch.dict(sys.modules, {"promptbarrier.gui": fake_gui}),
        mock.patch.object(desktop.sys, "stderr", None),
    ):
        assert desktop.main(["--check-runtime"]) == 2
    log = tmp_path / "promptbarrier" / "startup-error.log"
    assert "synthetic startup error" in log.read_text(encoding="utf-8")


def test_self_test_failure_returns_two_and_writes_log(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    fake_selftest = SimpleNamespace(
        run_gui_self_test=mock.Mock(side_effect=RuntimeError("synthetic self-test failure"))
    )
    with (
        mock.patch.dict(sys.modules, {"promptbarrier.desktop_selftest": fake_selftest}),
        mock.patch.object(desktop.sys, "stderr", None),
    ):
        assert desktop.main(["--self-test"]) == 2
    log = tmp_path / "promptbarrier" / "startup-error.log"
    assert "synthetic self-test failure" in log.read_text(encoding="utf-8")


def test_startup_log_paths_for_both_platform_families(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    monkeypatch.setattr(desktop.sys, "platform", "win32")
    assert desktop._startup_log_path() == (
        tmp_path / "local" / "promptbarrier" / "startup-error.log"
    )
    monkeypatch.delenv("LOCALAPPDATA", raising=False)
    fallback = desktop._startup_log_path()
    assert fallback.name == "startup-error.log"
    assert fallback.parent.name == "promptbarrier"

    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setattr(desktop.sys, "platform", "linux")
    assert desktop._startup_log_path() == (
        tmp_path / "state" / "promptbarrier" / "startup-error.log"
    )
    monkeypatch.delenv("XDG_STATE_HOME", raising=False)
    assert desktop._startup_log_path().name == "startup-error.log"


def test_startup_error_message_box_only_for_interactive_windows(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    shown: list[str] = []
    monkeypatch.setattr(desktop, "_show_message_box", shown.append)
    monkeypatch.setattr(desktop.sys, "platform", "win32")
    monkeypatch.setattr(desktop.sys, "stderr", None)
    monkeypatch.setattr(desktop, "_write_startup_log", lambda _error: None)

    assert desktop._show_startup_error(RuntimeError("boom"), check_runtime=False) == 2
    assert shown and "boom" in shown[0]

    shown.clear()
    assert desktop._show_startup_error(RuntimeError("boom"), check_runtime=True) == 2
    assert shown == []


def test_write_startup_log_returns_none_on_io_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    blocker = tmp_path / "file"
    blocker.write_text("x", encoding="utf-8")
    monkeypatch.setattr(desktop, "_startup_log_path", lambda: blocker / "startup-error.log")
    assert desktop._write_startup_log(RuntimeError("boom")) is None
