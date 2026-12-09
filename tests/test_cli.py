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
