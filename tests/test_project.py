from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from promptbarrier.config import ConfigError, load_config
from promptbarrier.project import ProjectRequest, build_project, create_project


def request_for(
    tmp_path: Path,
    prompt_path: Path,
    *,
    output_name: str = "gate.yaml",
    **overrides: object,
) -> ProjectRequest:
    values: dict[str, object] = {
        "prompt_path": prompt_path,
        "output_path": tmp_path / output_name,
        "base_url": "https://model.example.test/v1",
        "model": "synthetic-model",
        "api_key_env": "SYNTHETIC_API_KEY",
        "variable_values": {"order_id": "DEMO-42"},
        "expected_text": "已确认退款",
    }
    values.update(overrides)
    return ProjectRequest(**values)  # type: ignore[arg-type]


def test_create_project_reads_bom_uppercase_suffix_and_substitutes_variables(
    tmp_path: Path,
) -> None:
    prompt_path = tmp_path / "退款.PROMPT"
    source = (
        "处理 {{ order_id }}，再次确认 {{order_id}}。\r\n"
        r"保留 \{{literal}}、{{{triple}}}、{{ value | default('') }}。"
    )
    prompt_path.write_bytes(source.encode("utf-8-sig"))
    output = tmp_path / "gate.yaml"
    request = request_for(tmp_path, prompt_path)

    document, built = build_project(request)

    assert not output.exists()
    assert built.config_path == output
    assert built.case_id == "退款.PROMPT"
    assert built.variables == ("order_id",)
    assert built.api_key_env == "SYNTHETIC_API_KEY"
    assert document == {
        "version": 1,
        "endpoints": [
            {
                "name": "local",
                "provider": "openai-compatible",
                "base_url": "https://model.example.test/v1",
                "model": "synthetic-model",
                "api_key_env": "SYNTHETIC_API_KEY",
            }
        ],
        "cases": [
            {
                "id": "退款.PROMPT",
                "input": {
                    "messages": [
                        {
                            "role": "user",
                            "content": (
                                "处理 DEMO-42，再次确认 DEMO-42。\r\n"
                                r"保留 \{{literal}}、{{{triple}}}、"
                                "{{ value | default('') }}。"
                            ),
                        }
                    ]
                },
                "assert": {"type": "contains", "value": "已确认退款"},
            }
        ],
    }

    created = create_project(request)

    assert created == built
    raw = output.read_text(encoding="utf-8")
    assert raw.startswith("# 由 PromptBarrier 桌面端生成")
    parsed = yaml.safe_load(raw)
    assert parsed == document
    loaded = load_config(output)
    assert loaded.endpoints[0].base_url.host == "model.example.test"
    assert (
        loaded.cases[0].input.messages[0].content
        == document["cases"][0]["input"]["messages"][0]["content"]
    )

    before = output.read_bytes()
    with pytest.raises(ConfigError, match="已存在"):
        create_project(request)
    assert output.read_bytes() == before


def test_project_without_variables_or_env_omits_optional_fields(tmp_path: Path) -> None:
    prompt_path = tmp_path / "plain.txt"
    prompt_path.write_text("请输出已完成。\n", encoding="utf-8")
    output = tmp_path / "gate.yaml"

    created = create_project(
        request_for(
            tmp_path,
            prompt_path,
            api_key_env="   ",
            variable_values={},
            expected_text="已完成",
        )
    )

    document = yaml.safe_load(output.read_text(encoding="utf-8"))
    assert created.variables == ()
    assert created.api_key_env is None
    assert "api_key_env" not in document["endpoints"][0]
    assert document["cases"][0]["id"] == "plain.txt"
    assert document["cases"][0]["assert"] == {"type": "contains", "value": "已完成"}


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"variable_values": {}}, "请填写变量 order_id 的测试值"),
        ({"variable_values": {"order_id": "   "}}, "请填写变量 order_id 的测试值"),
        ({"expected_text": " \n"}, "请填写 contains 断言预期文本"),
        ({"base_url": " "}, "请填写模型端点 base_url"),
        ({"model": " "}, "请填写模型名称"),
        ({"api_key_env": "BAD-ENV!"}, "密钥环境变量名"),
        ({"base_url": "not-a-url"}, "新建项目配置预检失败"),
        ({"base_url": "https://user:pw@model.example.test/v1"}, "新建项目配置预检失败"),
    ],
)
def test_create_project_rejects_invalid_fields_without_writing(
    tmp_path: Path,
    overrides: dict[str, object],
    message: str,
) -> None:
    prompt_path = tmp_path / "prompt.md"
    prompt_path.write_text("处理 {{ order_id }}", encoding="utf-8")
    output = tmp_path / "gate.yaml"
    request = request_for(tmp_path, prompt_path, **overrides)

    with pytest.raises(ConfigError, match=message):
        create_project(request)

    assert not output.exists()


@pytest.mark.parametrize(
    ("content", "suffix", "message"),
    [
        (b"  \n", ".md", "不能为空"),
        (b"prompt", ".json", "仅支持"),
        (b"\xff\xfe", ".txt", "UTF-8"),
    ],
)
def test_create_project_rejects_bad_prompt_files(
    tmp_path: Path, content: bytes, suffix: str, message: str
) -> None:
    prompt_path = tmp_path / f"prompt{suffix}"
    prompt_path.write_bytes(content)
    output = tmp_path / "gate.yaml"

    with pytest.raises(ConfigError, match=message):
        create_project(request_for(tmp_path, prompt_path))

    assert not output.exists()


def test_create_project_rejects_missing_prompt_and_output_parent(tmp_path: Path) -> None:
    missing = tmp_path / "missing.md"
    output = tmp_path / "gate.yaml"
    with pytest.raises(ConfigError, match="无法读取提示词文件"):
        create_project(request_for(tmp_path, missing))
    assert not output.exists()

    prompt = tmp_path / "prompt.md"
    prompt.write_text("处理 {{ order_id }}", encoding="utf-8")
    missing_parent = tmp_path / "missing-dir" / "gate.yaml"
    with pytest.raises(ConfigError, match="无法创建配置文件"):
        create_project(request_for(tmp_path, prompt, output_path=missing_parent))
    assert not missing_parent.exists()
