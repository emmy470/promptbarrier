import re
import runpy
import sys
from importlib.metadata import version

import pytest
from typer.testing import CliRunner

from promptbarrier.cli import app


def test_module_help(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setattr(sys, "argv", ["promptbarrier", "--help"])

    with pytest.raises(SystemExit) as result:
        runpy.run_module("promptbarrier", run_name="__main__")

    assert result.value.code == 0
    help_text = re.sub(r"\x1b\[[0-9;]*m", "", capsys.readouterr().out)
    assert "--version" in help_text


def test_version_matches_installed_metadata() -> None:
    result = CliRunner().invoke(app, ["--version"])

    assert result.exit_code == 0
    assert result.output.strip() == f"promptbarrier {version('promptbarrier')}"


def test_gui_help_and_dispatch(monkeypatch: pytest.MonkeyPatch) -> None:
    runner = CliRunner()
    help_result = runner.invoke(app, ["gui", "--help"])
    assert help_result.exit_code == 0
    help_text = re.sub(r"\x1b\[[0-9;]*m", "", help_result.output)
    assert "--config" in help_text

    calls: list[list[str]] = []

    def fake_main(arguments: list[str]) -> int:
        calls.append(arguments)
        return 0

    monkeypatch.setattr("promptbarrier.desktop.main", fake_main)
    result = runner.invoke(app, ["gui", "--config", "sample.yaml"])
    assert result.exit_code == 0
    assert calls == [["--config", "sample.yaml"]]

    monkeypatch.setattr("promptbarrier.desktop.main", lambda _arguments: 7)
    failed = runner.invoke(app, ["gui"])
    assert failed.exit_code == 7
