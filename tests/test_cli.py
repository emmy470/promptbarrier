import runpy
import sys
from importlib.metadata import version

import pytest
from typer.testing import CliRunner

from promptcanon.cli import app


def test_module_help(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setattr(sys, "argv", ["promptcanon", "--help"])

    with pytest.raises(SystemExit) as result:
        runpy.run_module("promptcanon", run_name="__main__")

    assert result.value.code == 0
    assert "--version" in capsys.readouterr().out


def test_version_matches_installed_metadata() -> None:
    result = CliRunner().invoke(app, ["--version"])

    assert result.exit_code == 0
    assert result.output.strip() == f"promptcanon {version('promptcanon')}"
