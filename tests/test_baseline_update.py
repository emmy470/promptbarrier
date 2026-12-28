import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
import pytest
import yaml
from typer.testing import CliRunner, Result

from promptbarrier import cli
from promptbarrier.baseline import store

EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "gate.yaml"


@dataclass
class DemoEndpoint:
    tokens: int = 5
    fail_refund_request: bool = False
    valid_order: bool = True
    requests: list[dict[str, object]] = field(default_factory=list)

    def respond(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        self.requests.append(body)
        if body["messages"][0]["role"] == "system":
            reply = '{"order_id":"SYNTHETIC-D10","total":199.5}' if self.valid_order else "{}"
        else:
            if self.fail_refund_request:
                return httpx.Response(403)
            reply = "7 天"
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": reply}}],
                "usage": {"prompt_tokens": self.tokens, "completion_tokens": 0},
            },
        )


@pytest.fixture
def demo(monkeypatch: pytest.MonkeyPatch) -> DemoEndpoint:
    endpoint = DemoEndpoint()
    monkeypatch.setattr(
        cli,
        "AsyncClient",
        lambda: httpx.AsyncClient(transport=httpx.MockTransport(endpoint.respond)),
    )
    return endpoint


@pytest.fixture
def document() -> dict[str, Any]:
    config = yaml.safe_load(EXAMPLE.read_text(encoding="utf-8"))
    config["endpoints"][0].update(price_per_1k_input=1.0, price_per_1k_output=0.0)
    config["thresholds"]["max_total_cost_increase_pct"] = 20
    return config


@pytest.fixture
def config_path(tmp_path: Path) -> Path:
    directory = tmp_path / "project"
    directory.mkdir()
    return directory / "gate.yaml"


def write_config(path: Path, document: dict[str, Any]) -> None:
    path.write_text(yaml.safe_dump(document, allow_unicode=True), encoding="utf-8")


def update(path: Path, *args: str) -> Result:
    return CliRunner().invoke(cli.app, ["baseline", "update", "--config", str(path), *args])


def run(path: Path) -> Result:
    return CliRunner().invoke(cli.app, ["run", "--config", str(path), "--format", "json"])


def test_update_records_reason_and_run_reads_the_new_baseline(
    config_path: Path, document: dict[str, Any], demo: DemoEndpoint
) -> None:
    document["baseline"] = "snapshots/gate.baseline.json"
    write_config(config_path, document)
    target = config_path.parent / document["baseline"]
    initial = update(config_path)

    assert initial.exit_code == 0
    assert len(demo.requests) == 2
    old = json.loads(target.read_bytes())
    assert old["version"] == 1 and "reason" not in old
    assert old["endpoints"]["local-demo"]["total_cost_usd"] == 0.01

    demo.tokens = 7
    document["cases"][0]["input"]["messages"][-1]["content"] += " 请保留原有字段。"
    write_config(config_path, document)
    before = run(config_path)
    assert before.exit_code == 1
    assert {issue["rule"] for issue in json.loads(before.stdout)["gate"]["issues"]} == {
        "cases_digest_changed",
        "max_total_cost_increase_pct",
    }

    reason = " 调整合成订单提示词并接受模拟费用变化 "
    updated = update(config_path, "--reason", reason)

    assert updated.exit_code == 0 and "通过 2 | 失败 0" in updated.stdout
    assert str(target) in updated.stdout
    snapshot = store.load_baseline(target)
    assert snapshot is not None and snapshot.reason == reason
    assert snapshot.cases_digest != old["cases_digest"]
    assert snapshot.endpoints["local-demo"].total_cost_usd == 0.014
    assert "SYNTHETIC-D10" not in target.read_text(encoding="utf-8")
    assert reason not in json.dumps(demo.requests, ensure_ascii=False)

    after = run(config_path)
    assert after.exit_code == 0
    gate = json.loads(after.stdout)["gate"]
    assert not gate["issues"]
    assert gate["comparison"]["endpoints"]["local-demo"]["total_cost_increase_pct"] == 0


def test_update_and_run_agree_on_default_paths(
    monkeypatch: pytest.MonkeyPatch, config_path: Path, document: dict[str, Any], demo: DemoEndpoint
) -> None:
    del document["baseline"]
    write_config(config_path, document)
    monkeypatch.chdir(config_path.parent)
    runner = CliRunner()
    result = runner.invoke(cli.app, ["baseline", "update"])

    assert result.exit_code == 0
    assert (config_path.parent / "gate.baseline.json").is_file()
    demo.tokens = 7
    assert runner.invoke(cli.app, ["run"]).exit_code == 1


def test_update_accepts_an_absolute_baseline_path(
    tmp_path: Path, config_path: Path, document: dict[str, Any], demo: DemoEndpoint
) -> None:
    target = tmp_path / "absolute" / "snapshot.json"
    document["baseline"] = str(target)
    write_config(config_path, document)
    result = update(config_path, "--reason", "合成验收")

    assert result.exit_code == 0 and target.is_file()
    assert len(demo.requests) == 2


def test_update_records_failed_assertions_and_run_applies_its_gate(
    config_path: Path, document: dict[str, Any], demo: DemoEndpoint
) -> None:
    demo.valid_order = False
    write_config(config_path, document)
    recorded = update(config_path)

    assert recorded.exit_code == 0 and "通过 1 | 失败 1" in recorded.stdout
    snapshot = store.load_baseline(config_path.parent / document["baseline"])
    assert snapshot is not None
    assert snapshot.endpoints["local-demo"].cases["order-summary-valid-json"].status == "fail"
    result = run(config_path)
    assert result.exit_code == 1
    assert "fail_on_critical_tag" in result.stdout


@pytest.mark.parametrize(("failure", "code"), [("config", 2), ("http", 3)])
def test_update_keeps_original_baseline_on_incomplete_evaluation(
    monkeypatch: pytest.MonkeyPatch,
    config_path: Path,
    document: dict[str, Any],
    demo: DemoEndpoint,
    failure: str,
    code: int,
) -> None:
    write_config(config_path, document)
    assert update(config_path).exit_code == 0
    target = config_path.parent / document["baseline"]
    original = target.read_bytes()
    if failure == "config":
        key = "PROMPTBARRIER_TEST_UPDATE_MISSING_KEY"
        monkeypatch.delenv(key, raising=False)
        document["endpoints"][0]["api_key_env"] = key
        write_config(config_path, document)
        diagnostic = key
    else:
        demo.fail_refund_request = True
        diagnostic = "HTTP 403"
    result = update(config_path, "--reason", "测试失败保护")

    assert result.exit_code == code
    assert diagnostic in result.stderr
    assert not result.stdout
    assert target.read_bytes() == original


def test_update_rejects_blank_reason_before_evaluation(
    config_path: Path, document: dict[str, Any], demo: DemoEndpoint
) -> None:
    write_config(config_path, document)
    result = update(config_path, "--reason", " \t\n")

    assert result.exit_code == 2 and "--reason" in result.stderr
    assert not demo.requests
    assert not (config_path.parent / document["baseline"]).exists()


def test_update_rejects_an_existing_nonbaseline_file(
    config_path: Path, document: dict[str, Any], demo: DemoEndpoint
) -> None:
    document["baseline"] = config_path.name
    write_config(config_path, document)
    original = config_path.read_bytes()
    result = update(config_path)

    assert result.exit_code == 2 and "基线文件" in result.stderr
    assert not demo.requests
    assert config_path.read_bytes() == original


def test_update_keeps_original_baseline_when_replacement_fails(
    monkeypatch: pytest.MonkeyPatch,
    config_path: Path,
    document: dict[str, Any],
    demo: DemoEndpoint,
) -> None:
    write_config(config_path, document)
    assert update(config_path).exit_code == 0
    target = config_path.parent / document["baseline"]
    original = target.read_bytes()
    demo.tokens = 7

    def deny_replace(source: Path, destination: Path) -> None:
        assert source.parent == destination.parent == target.parent
        raise PermissionError("synthetic write error")

    monkeypatch.setattr(os, "replace", deny_replace)
    result = update(config_path, "--reason", "测试原子替换失败")

    assert result.exit_code == 2 and "无法写入基线文件" in result.stderr
    assert target.read_bytes() == original
    assert not list(target.parent.glob(f".{target.name}.*.tmp"))
