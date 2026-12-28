import json
import os
from pathlib import Path

import httpx
import pytest
import yaml
from typer.testing import CliRunner

from promptbarrier import cli
from promptbarrier.config import ConfigError
from promptbarrier.report.records import LAST_REPORT, load_reports


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> list[httpx.Request]:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("EXAMPLE_KEY", "SYNTHETIC-KEY")
    Path("gate.yaml").write_text(
        """\
version: 1
defaults: {concurrency: 1}
endpoints:
  - name: candidate
    provider: openai-compatible
    model: synthetic-model
    base_url: https://candidate.example.test/v1
    api_key_env: EXAMPLE_KEY
cases:
  - id: mixed
    samples: 3
    tags: [critical]
    input:
      messages: [{role: user, content: SYNTHETIC-PROMPT}]
    assert:
      - {type: contains, value: OK}
      - {type: not_regex, value: BAD}
  - id: single
    input:
      messages: [{role: user, content: SYNTHETIC-PROMPT}]
    assert: {type: contains, value: OK}
thresholds: {fail_on_critical_tag: true, min_pass_rate: 0}
""",
        encoding="utf-8",
    )
    requests: list[httpx.Request] = []

    def respond(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        text = "OK BAD PRIVATE-REPLY" if len(requests) == 2 else "OK PRIVATE-REPLY"
        return httpx.Response(200, json={"choices": [{"message": {"content": text}}]})

    monkeypatch.setattr(
        cli, "AsyncClient", lambda: httpx.AsyncClient(transport=httpx.MockTransport(respond))
    )
    return requests


def test_snapshot_is_opt_in_and_uses_the_public_json(project: list[httpx.Request]) -> None:
    runner = CliRunner()
    assert runner.invoke(cli.app, ["run"]).exit_code == 1
    assert not LAST_REPORT.parent.exists()
    run = runner.invoke(cli.app, ["run", "--save-last", "--format", "json"])
    assert run.exit_code == 0, run.output
    assert len(project) == 8
    text = LAST_REPORT.read_text(encoding="utf-8")
    assert text == run.stdout
    assert all(
        value not in text for value in ("PRIVATE-REPLY", "SYNTHETIC-KEY", "SYNTHETIC-PROMPT")
    )
    (saved,) = load_reports(LAST_REPORT)
    assert saved.summary == {"pass": 2, "fail": 0, "flaky": 0, "error": 0}
    assert saved.gate is not None and saved.gate.exit_code == 0
    assert [case.sample_fraction for case in saved.results] == ["3/3", "1/1"]


@pytest.mark.parametrize("code", [2, 3])
def test_evaluation_errors_are_saved_with_original_exit_codes(
    project: list[httpx.Request], monkeypatch: pytest.MonkeyPatch, code: int
) -> None:
    if code == 2:
        monkeypatch.delenv("EXAMPLE_KEY")
    else:
        transport = httpx.MockTransport(lambda _: httpx.Response(403, text="PRIVATE-REPLY"))
        monkeypatch.setattr(cli, "AsyncClient", lambda: httpx.AsyncClient(transport=transport))
    run = CliRunner().invoke(cli.app, ["run", "--save-last"])
    assert run.exit_code == code, run.output
    (saved,) = load_reports(LAST_REPORT)
    assert saved.gate is not None and saved.gate.exit_code == code
    assert saved.summary["error"] == 2
    assert "PRIVATE-REPLY" not in LAST_REPORT.read_text(encoding="utf-8")
    report = CliRunner().invoke(cli.app, ["report", "--format", "html"])
    assert report.exit_code == 0, report.output
    assert f"门禁退出码 {code}" in report.stdout and "PRIVATE-REPLY" not in report.stdout


def test_save_last_protects_config_and_baseline(project: list[httpx.Request]) -> None:
    runner = CliRunner()
    config = Path("gate.yaml")
    LAST_REPORT.parent.mkdir()
    LAST_REPORT.write_bytes(config.read_bytes())
    conflict = runner.invoke(cli.app, ["run", "--config", str(LAST_REPORT), "--save-last"])
    assert conflict.exit_code == 2 and "最近报告路径" in conflict.stderr
    assert LAST_REPORT.read_bytes() == config.read_bytes()
    LAST_REPORT.unlink()
    settings = yaml.safe_load(config.read_text(encoding="utf-8"))
    settings["baseline"] = str(LAST_REPORT)
    config.write_text(yaml.safe_dump(settings), encoding="utf-8")
    conflict = runner.invoke(cli.app, ["run", "--save-last"])
    assert conflict.exit_code == 2 and "最近报告路径" in conflict.stderr
    assert not LAST_REPORT.exists()
    assert not project


def test_failed_replace_preserves_previous_snapshot(
    project: list[httpx.Request], monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail_replace(staged: Path, target: Path) -> None:
        assert target == LAST_REPORT
        assert json.loads(staged.read_bytes())["gate"]["exit_code"] == 1
        raise PermissionError("synthetic error")

    LAST_REPORT.parent.mkdir()
    LAST_REPORT.write_bytes(b"previous")
    monkeypatch.setattr(os, "replace", fail_replace)
    result = CliRunner().invoke(cli.app, ["run", "--save-last"])
    assert result.exit_code == 2 and "无法写入" in result.stderr
    assert LAST_REPORT.read_bytes() == b"previous"
    assert list(LAST_REPORT.parent.iterdir()) == [LAST_REPORT]


@pytest.mark.parametrize(
    "field", ["summary", "sample_count", "order", "assertion", "status", "passed_samples"]
)
def test_reject_inconsistent_saved_data(project: list[httpx.Request], field: str) -> None:
    run = CliRunner().invoke(cli.app, ["run", "--format", "json"])
    document = json.loads(run.stdout)
    mixed = document["results"][0]
    if field == "summary":
        document["summary"]["flaky"] = 0
    elif field == "order":
        mixed["samples"].reverse()
    elif field == "assertion":
        mixed["samples"][0]["assertions"][0]["number"] = 3
    elif field == "status":
        mixed["status"] = "pass"
    else:
        mixed[field] += 1
    path = Path("bad.json")
    path.write_text(json.dumps(document), encoding="utf-8")
    with pytest.raises(ConfigError, match="校验失败"):
        load_reports(path)


@pytest.mark.parametrize("format_name", ["markdown", "html"])
def test_report_replays_one_blocked_run_without_a_project(
    project: list[httpx.Request], monkeypatch: pytest.MonkeyPatch, format_name: str
) -> None:
    runner = CliRunner()
    live = runner.invoke(cli.app, ["run", "--format", format_name, "--save-last"])
    assert live.exit_code == 1, live.output
    Path("gate.yaml").unlink()
    monkeypatch.delenv("EXAMPLE_KEY")
    before = LAST_REPORT.read_bytes()
    replay = runner.invoke(cli.app, ["report", "--last", "--format", format_name])
    assert replay.exit_code == 0 and replay.stdout == live.stdout
    if format_name == "markdown":
        assert "门禁退出码 `1`" in replay.stdout and "| FLAKY | 2/3 |" in replay.stdout
        assert runner.invoke(cli.app, ["report"]).stdout == live.stdout
    else:
        assert "门禁阻断" in replay.stdout and "样本通过 2/3" in replay.stdout
        assert "样本 2/3" in replay.stdout and "断言 2 · not_regex" in replay.stdout
        assert 'class="case-flaky" open' in replay.stdout and "仅看未通过" in replay.stdout
    assert len(project) == 4 and LAST_REPORT.read_bytes() == before
    assert list(Path.cwd().iterdir()) == [LAST_REPORT.parent.resolve()]


def test_offline_report_escapes_text_ignores_unknown_fields_and_accepts_old_json(
    project: list[httpx.Request],
) -> None:
    runner = CliRunner()
    document = json.loads(runner.invoke(cli.app, ["run", "--format", "json"]).stdout)
    sample = document["results"][0]["samples"][1]
    sample["assertions"][0]["reason"] = '<em>x</em> | @user\n<script>alert("x")</script>'
    single = document["results"][1]
    del single["assertions"]
    single["messages"] = ["PRIVATE-REPLY"]
    document["gate"]["issues"][0]["message"] = '<img src="remote">'
    source = Path("before.json")
    source.write_text(json.dumps(document), encoding="utf-8-sig")
    before = source.read_bytes()
    for fmt in ("md", "html"):
        path = Path(f"评测.{fmt}")
        args = ["report", "--input", str(source), "--format", fmt, "-o", str(path)]
        result = runner.invoke(cli.app, args)
        assert result.exit_code == 0 and not result.stdout
        text = path.read_text(encoding="utf-8")
        for value in ("<em>", "<script", '<img src="remote">', "PRIVATE-REPLY", "SYNTHETIC-KEY"):
            assert value not in text
        if fmt == "html":
            assert "&lt;script&gt;" in text and "&lt;img" in text
            assert "default-src 'none'" in text and 'src="data:image/png;base64,' in text
        else:
            assert "&#124; &#64;user" in text and "&#60;script&#62;" in text
        assert runner.invoke(cli.app, args).exit_code == 2
        assert path.read_text(encoding="utf-8") == text
    assert source.read_bytes() == before and len(project) == 4


def test_demo_report_preserves_scenarios_and_baseline_deltas(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    runner = CliRunner()
    demo = runner.invoke(cli.app, ["demo", "--format", "json"])
    source = Path("demo.json")
    source.write_text(demo.stdout, encoding="utf-8")
    args = ["report", "--input", str(source)]
    html = runner.invoke(cli.app, [*args, "--format", "html"])
    assert html.exit_code == 0, html.output
    assert html.stdout.count("门禁退出码 0") == 2 and html.stdout.count("门禁退出码 1") == 1
    assert "基线 100.00% · -25.00 个百分点" in html.stdout and "回复指纹已变化" in html.stdout
    assert "P95 延迟" in html.stdout and "估算总费用" in html.stdout
    assert "输入 120 token" in html.stdout and "输出 45 token" in html.stdout
    md = runner.invoke(cli.app, args)
    assert md.exit_code == 0 and md.stdout.count("## promptbarrier 合成演示") == 3
    assert [line for line in md.stdout.splitlines() if line.startswith("门禁退出码")] == [
        f"门禁退出码 `{code}`" for code in (0, 1, 0)
    ]
    document = json.loads(demo.stdout)
    document["scenarios"][1]["exit_code"] = 0
    source.write_text(json.dumps(document), encoding="utf-8")
    assert runner.invoke(cli.app, args).exit_code == 2


def test_report_rejects_missing_conflicting_and_damaged_inputs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    runner = CliRunner()
    missing = runner.invoke(cli.app, ["report", "--last"])
    assert missing.exit_code == 2 and "run --save-last" in missing.stderr
    args = ["report", "--input", "bad.json", "-o", "out.md"]
    conflict = runner.invoke(cli.app, [*args, "--last"])
    assert conflict.exit_code == 2 and "--input" in conflict.stderr
    for data in (b"\xff", b'{"x":NaN}', b'{"x":1,"x":2}', b'{"results":"PRIVATE-REPLY"}'):
        Path("bad.json").write_bytes(data)
        failed = runner.invoke(cli.app, args)
        assert failed.exit_code == 2 and failed.stderr and not failed.stdout
        assert "PRIVATE-REPLY" not in failed.stderr and not Path("out.md").exists()


def test_report_rejects_invalid_gate_and_protects_input(project: list[httpx.Request]) -> None:
    runner = CliRunner()
    document = json.loads(runner.invoke(cli.app, ["run", "--format", "json"]).stdout)
    path = Path("saved.json")
    source = json.dumps(document).encode()
    path.write_bytes(source)
    args = ["report", "--input", str(path)]
    assert runner.invoke(cli.app, [*args, "--output", str(path)]).exit_code == 2
    assert path.read_bytes() == source
    for code in (True, 0, 4):
        document["gate"]["exit_code"] = code
        path.write_text(json.dumps(document), encoding="utf-8")
        assert runner.invoke(cli.app, args).exit_code == 2
