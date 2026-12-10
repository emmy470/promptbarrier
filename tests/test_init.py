from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

from promptbarrier.cli import app


def test_init_preserves_prompts_and_extracts_simple_variables(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    prompts = tmp_path / "prompts"
    nested = prompts / "客服"
    nested.mkdir(parents=True)
    text = (
        "查询 {{ order_id }}，参考 {{ channel }} 和 {{order_id}}。\r\n"
        r"保留 \{{literal}}、{{{triple}}}、{{ order.id }}、{{ value | default('') }}。"
    )
    (nested / "refund.md").write_bytes(text.encode("utf-8-sig"))
    (nested / "refund.TXT").write_text("无变量\n", encoding="utf-8")
    (prompts / "first.prompt").write_text("需要 {{_key1}}\n", encoding="utf-8")
    (prompts / "empty.txt").write_text("\n  ", encoding="utf-8")
    (prompts / "ignore.json").write_bytes(b"\xff")

    runner = CliRunner()
    result = runner.invoke(app, ["init"])
    assert result.exit_code == 0, result.output
    assert "共 3 条用例" in result.stdout
    path = tmp_path / "gate.yaml"
    created = path.read_text(encoding="utf-8")
    document = yaml.safe_load(created)
    assert document["version"] == 1
    first, plain, template = document["cases"]
    assert [case["id"] for case in document["cases"]] == [
        "first.prompt",
        "客服/refund.TXT",
        "客服/refund.md",
    ]
    assert first["description"] == "待填写变量 _key1"
    assert "description" not in plain
    assert template["description"] == "待填写变量 order_id、channel"
    assert template["input"]["messages"] == [{"role": "user", "content": text}]
    assert template["assert"] == {"type": "contains", "value": None}

    incomplete = runner.invoke(app, ["run"])
    assert incomplete.exit_code == 2
    assert "endpoints[0].model" in incomplete.stderr
    assert "cases[0].assert.value" in incomplete.stderr


def test_init_uses_custom_paths_and_preserves_existing_output(tmp_path: Path) -> None:
    prompts = tmp_path / "已有 提示词"
    prompts.mkdir()
    (prompts / "message.txt").write_text("简单提示词", encoding="utf-8")
    output = tmp_path / "custom gate.yaml"
    args = ["init", "--prompt-dir", str(prompts), "--output", str(output)]
    runner = CliRunner()

    assert runner.invoke(app, args).exit_code == 0
    before = output.read_bytes()
    result = runner.invoke(app, args)
    assert result.exit_code == 2
    assert "已存在" in result.stderr
    assert output.read_bytes() == before


@pytest.mark.parametrize(
    ("fixture", "reason"),
    [("absent", "无法扫描"), ("blank", "没有非空"), ("invalid-utf8", "须使用 UTF-8")],
)
def test_init_leaves_no_output_on_input_error(tmp_path: Path, fixture: str, reason: str) -> None:
    prompts = tmp_path / "prompts"
    if fixture != "absent":
        prompts.mkdir()
        body = b"\xff" if fixture == "invalid-utf8" else b"    \n"
        (prompts / "template.txt").write_bytes(body)
    output = tmp_path / "gate.yaml"

    result = CliRunner().invoke(
        app, ["init", "--prompt-dir", str(prompts), "--output", str(output)]
    )
    assert result.exit_code == 2
    assert reason in result.stderr
    assert not output.exists()


def test_init_skips_linked_files_and_directories(tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "outside.txt").write_text("仅供链接测试", encoding="utf-8")
    prompts = tmp_path / "prompts"
    prompts.mkdir()
    (prompts / "local.txt").write_text("本地测试", encoding="utf-8")
    try:
        (prompts / "linked-dir").symlink_to(outside, target_is_directory=True)
        (prompts / "linked-file.txt").symlink_to(outside / "outside.txt")
    except OSError as exc:
        pytest.skip(f"无法在当前运行环境创建符号链接（{type(exc).__name__}）")
    output = tmp_path / "gate.yaml"
    args = ["init", "--prompt-dir", str(prompts), "--output", str(output)]

    assert CliRunner().invoke(app, args).exit_code == 0
    document = yaml.safe_load(output.read_text(encoding="utf-8"))
    assert [case["id"] for case in document["cases"]] == ["local.txt"]
