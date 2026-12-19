from codecs import BOM_UTF8
from copy import deepcopy
from pathlib import Path
from typing import Any

import pytest
import yaml

from promptbarrier.config import ConfigError, load_config
from promptbarrier.models import JsonSchemaAssertion, JudgeAssertion, TextAssertion

EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "gate.yaml"


@pytest.fixture
def document() -> dict[str, Any]:
    return {
        "version": 1,
        "endpoints": [
            {
                "name": "demo",
                "provider": "openai-compatible",
                "base_url": "https://example.test/v1",
                "model": "synthetic",
            }
        ],
        "cases": [
            {
                "id": "summary",
                "input": {"messages": [{"role": "user", "content": "Return OK"}]},
                "assert": {"type": "exact", "value": "OK"},
            }
        ],
    }


def write_config(directory: Path, document: dict[str, Any]) -> Path:
    path = directory / "gate.yaml"
    path.write_text(yaml.safe_dump(document, allow_unicode=True), encoding="utf-8")
    return path


def use_content_file(document: dict[str, Any], reference: object) -> None:
    message = document["cases"][0]["input"]["messages"][0]
    del message["content"]
    message["content_file"] = reference


def test_loads_example() -> None:
    config = load_config(EXAMPLE)

    assert [endpoint.name for endpoint in config.endpoints] == ["local-demo"]
    assert [case.id for case in config.cases] == [
        "order-summary-valid-json",
        "refund-policy-mentions-window",
    ]
    assert isinstance(config.cases[0].assertion, JsonSchemaAssertion)
    assert config.cases[0].input.messages[1].content == "合成订单 DEMO-001，共 199.50 元。"
    assert config.thresholds.min_pass_rate == 0.95
    assert config.thresholds.fail_on_critical_tag is True
    assert config.baseline == "gate.baseline.json"


def test_content_file_resolves_from_config_directory_and_uses_utf8_bom(
    tmp_path: Path,
    document: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    prompts = tmp_path / "prompts"
    prompts.mkdir()
    (prompts / "system.md").write_bytes(BOM_UTF8 + "合成系统提示词\n".encode())
    use_content_file(document, "prompts/system.md")
    path = write_config(tmp_path, document)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)

    config = load_config(path)
    message = config.cases[0].input.messages[0]

    assert message.content == "合成系统提示词\n"
    assert message.content_file == "prompts/system.md"
    assert message.model_dump() == {
        "role": "user",
        "content": "合成系统提示词\n",
    }


@pytest.mark.parametrize(
    ("content", "content_file"),
    [
        ("合成文本", "prompts/system.md"),
        (None, None),
    ],
)
def test_content_and_content_file_are_mutually_exclusive(
    tmp_path: Path,
    document: dict[str, Any],
    content: str | None,
    content_file: str | None,
) -> None:
    message = document["cases"][0]["input"]["messages"][0]
    message["content"] = content
    message["content_file"] = content_file

    with pytest.raises(ConfigError) as result:
        load_config(write_config(tmp_path, document))

    assert "cases[0].input.messages[0].content" in str(result.value)
    assert "content 与 content_file 须且只能填写一个" in str(result.value)


@pytest.mark.parametrize(
    "reference",
    [
        "/outside.md",
        r"C:\outside.md",
        "../outside.md",
        "prompts\\system.md",
        "prompts/system.json",
        "missing.md",
    ],
)
def test_content_file_rejects_unsafe_or_unsupported_paths(
    tmp_path: Path, document: dict[str, Any], reference: str
) -> None:
    prompts = tmp_path / "prompts"
    prompts.mkdir()
    (prompts / "system.md").write_text("合成提示词", encoding="utf-8")
    (prompts / "system.json").write_text("{}", encoding="utf-8")
    use_content_file(document, reference)

    with pytest.raises(ConfigError) as result:
        load_config(write_config(tmp_path, document))

    assert "cases[0].input.messages[0].content_file" in str(result.value)
    assert "content_file" in str(result.value)


@pytest.mark.parametrize("through_directory", [False, True])
def test_content_file_rejects_symbolic_links(
    tmp_path: Path, document: dict[str, Any], through_directory: bool
) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "system.md").write_text("外部提示词", encoding="utf-8")
    prompts = tmp_path / "prompts"
    prompts.mkdir()
    try:
        if through_directory:
            (prompts / "linked").symlink_to(outside, target_is_directory=True)
            reference = "prompts/linked/system.md"
        else:
            (prompts / "linked.md").symlink_to(outside / "system.md")
            reference = "prompts/linked.md"
    except OSError as exc:
        pytest.skip(f"无法在当前运行环境创建符号链接（{type(exc).__name__}）")
    use_content_file(document, reference)

    with pytest.raises(ConfigError, match="不得经过符号链接或 Windows 目录联接"):
        load_config(write_config(tmp_path, document))


def test_content_file_requires_utf8_and_a_regular_file(
    tmp_path: Path, document: dict[str, Any]
) -> None:
    prompts = tmp_path / "prompts"
    prompts.mkdir()
    (prompts / "invalid.txt").write_bytes(b"\xff")
    use_content_file(document, "prompts/invalid.txt")

    with pytest.raises(ConfigError, match="须使用 UTF-8"):
        load_config(write_config(tmp_path, document))

    (prompts / "looks-like.md").mkdir()
    document["cases"][0]["input"]["messages"][0]["content_file"] = "prompts/looks-like.md"
    with pytest.raises(ConfigError, match="须指向普通文件"):
        load_config(write_config(tmp_path, document))


def test_default_path_accepts_utf8_bom(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "gate.yaml"
    path.write_bytes(BOM_UTF8 + EXAMPLE.read_bytes())
    monkeypatch.chdir(tmp_path)

    assert load_config().version == 1


def test_yaml_merge_allows_explicit_override(tmp_path: Path, document: dict[str, Any]) -> None:
    path = tmp_path / "gate.yaml"
    defaults = "defaults:\n  <<: [&timing {timeout_s: 8}, *timing]\n  timeout_s: 3\n"
    path.write_text(defaults + yaml.safe_dump(document), encoding="utf-8")

    assert load_config(path).defaults.timeout_s == 3


def test_defaults_without_resolving_key_env(tmp_path: Path, document: dict[str, Any]) -> None:
    document["endpoints"][0]["api_key_env"] = "SYNTHETIC_MODEL_KEY"
    document["endpoints"][0]["price_per_1k_input"] = 0
    config = load_config(write_config(tmp_path, document))

    assert config.defaults.model_dump() == {
        "timeout_s": 30.0,
        "temperature": 0.0,
        "max_tokens": 1024,
        "concurrency": 8,
        "samples": 1,
    }
    assert config.thresholds.min_pass_rate is None
    assert config.thresholds.min_sample_pass_rate == 1.0
    assert config.thresholds.fail_on_critical_tag is False
    assert config.endpoints[0].api_key_env == "SYNTHETIC_MODEL_KEY"
    assert config.endpoints[0].price_per_1k_input == 0
    assert config.endpoints[0].price_per_1k_output is None
    assert config.cases[0].weight == 1
    assert config.cases[0].samples is None
    assert config.cases[0].expect == "pass"
    assert config.baseline is None


def test_sampling_config_supports_global_default_case_override_and_sample_threshold(
    tmp_path: Path, document: dict[str, Any]
) -> None:
    document["defaults"] = {"samples": 3}
    document["cases"][0]["samples"] = 2
    document["thresholds"] = {"min_sample_pass_rate": 0.67}
    document["cases"].append(
        {
            "id": "inherits-default",
            "input": {"messages": [{"role": "user", "content": "Return OK"}]},
            "assert": {"type": "exact", "value": "OK"},
        }
    )

    config = load_config(write_config(tmp_path, document))

    assert config.defaults.samples == 3
    assert config.cases[0].samples == 2
    assert config.cases[1].samples is None
    assert config.thresholds.min_sample_pass_rate == 0.67


@pytest.mark.parametrize(
    ("assertion_type", "value"),
    [
        ("exact", ""),
        ("contains", "第一行\n第二行"),
        ("not_contains", " "),
        ("regex", r"^A\d+$"),
        ("not_regex", r"^FORBIDDEN$"),
    ],
)
def test_text_assertions_preserve_values(
    tmp_path: Path, document: dict[str, Any], assertion_type: str, value: str
) -> None:
    document["cases"][0]["assert"] = {"type": assertion_type, "value": value}
    document["cases"][0]["expect"] = "fail"

    case = load_config(write_config(tmp_path, document)).cases[0]

    assert isinstance(case.assertion, TextAssertion)
    assert case.assertion.value == value
    assert case.expect == "fail"


@pytest.mark.parametrize(
    "schema",
    [
        False,
        {"$schema": "http://json-schema.org/draft-07/schema#", "type": "array"},
        {"$schema": "https://json-schema.org/draft/2020-12/schema#", "type": "array"},
    ],
)
def test_boolean_schema_and_declared_draft(
    tmp_path: Path, document: dict[str, Any], schema: object
) -> None:
    document["cases"][0]["assert"] = {"type": "json_schema", "json_schema": schema}

    assertion = load_config(write_config(tmp_path, document)).cases[0].assertion

    assert isinstance(assertion, JsonSchemaAssertion)
    assert assertion.json_schema == schema


def test_judge_can_reference_named_endpoint(tmp_path: Path, document: dict[str, Any]) -> None:
    document["cases"][0]["assert"] = {
        "type": "llm_judge",
        "endpoint": "demo",
        "rubric": "是否概述订单金额",
        "min_score": 0.8,
    }

    assertion = load_config(write_config(tmp_path, document)).cases[0].assertion

    assert isinstance(assertion, JudgeAssertion)
    assert assertion.endpoint == "demo"
    assert assertion.min_score == 0.8


@pytest.mark.parametrize(
    ("location", "value", "error_path"),
    [
        (("version",), True, "version"),
        (("version",), 1.0, "version"),
        (("version",), "1", "version"),
        (("version",), 2, "version"),
        (("defaults",), {"timeout_s": 0}, "defaults.timeout_s"),
        (("defaults",), {"concurrency": "2"}, "defaults.concurrency"),
        (("defaults",), {"temperature": float("inf")}, "defaults.temperature"),
        (("defaults",), {"samples": 0}, "defaults.samples"),
        (("defaults",), {"samples": "3"}, "defaults.samples"),
        (("defaults",), {"samples": True}, "defaults.samples"),
        (("endpoints",), [], "endpoints"),
        (("endpoints", 0, "provider"), "other", "endpoints[0].provider"),
        (("endpoints", 0, "base_url"), "file:///demo", "endpoints[0].base_url"),
        (
            ("endpoints", 0, "base_url"),
            "https://example.test/v1?key=placeholder",
            "endpoints[0].base_url",
        ),
        (("endpoints", 0, "api_key_env"), "invalid key", "endpoints[0].api_key_env"),
        (("endpoints", 0, "price_per_1k_output"), -1, "endpoints[0].price_per_1k_output"),
        (("cases",), [], "cases"),
        (("cases", 0, "id"), "  ", "cases[0].id"),
        (("cases", 0, "input"), {}, "cases[0].input.messages"),
        (("cases", 0, "input", "messages"), [], "cases[0].input.messages"),
        (("cases", 0, "input", "messages", 0, "role"), "tool", "cases[0].input.messages[0].role"),
        (("cases", 0, "weight"), 0, "cases[0].weight"),
        (("cases", 0, "samples"), 0, "cases[0].samples"),
        (("cases", 0, "samples"), "2", "cases[0].samples"),
        (("cases", 0, "samples"), False, "cases[0].samples"),
        (("cases", 0, "expect"), "unknown", "cases[0].expect"),
        (("cases", 0, "assert"), {}, "cases[0].assert.type"),
        (("cases", 0, "assert"), {"type": "unknown"}, "cases[0].assert.type"),
        (("cases", 0, "assert"), {"type": "contains"}, "cases[0].assert.value"),
        (("cases", 0, "assert"), {"type": "regex", "value": "["}, "cases[0].assert.value"),
        (
            ("cases", 0, "assert"),
            {"type": "json_schema", "json_schema": {"type": "unrecognized"}},
            "cases[0].assert.json_schema.type",
        ),
        (
            ("cases", 0, "assert"),
            {"type": "json_schema", "json_schema": {"$schema": "https://example.test/unknown"}},
            "cases[0].assert.json_schema.$schema",
        ),
        (
            ("cases", 0, "assert"),
            {"type": "json_schema", "json_schema": {"$schema": 1}},
            "cases[0].assert.json_schema.$schema",
        ),
        (
            ("cases", 0, "assert"),
            {"type": "json_schema", "json_schema": 3},
            "cases[0].assert.json_schema",
        ),
        (
            ("cases", 0, "assert"),
            {"type": "llm_judge", "endpoint": "demo", "rubric": "评分", "min_score": 1.01},
            "cases[0].assert.min_score",
        ),
        (("thresholds",), {"min_pass_rate": 1.01}, "thresholds.min_pass_rate"),
        (("thresholds",), {"min_sample_pass_rate": -0.01}, "thresholds.min_sample_pass_rate"),
        (("thresholds",), {"min_sample_pass_rate": 1.01}, "thresholds.min_sample_pass_rate"),
        (("thresholds",), {"min_sample_pass_rate": "0.67"}, "thresholds.min_sample_pass_rate"),
        (("thresholds",), {"max_case_cost_usd": -0.01}, "thresholds.max_case_cost_usd"),
        (
            ("thresholds",),
            {"max_total_cost_increase_pct": -1},
            "thresholds.max_total_cost_increase_pct",
        ),
        (("thresholds",), {"max_p95_latency_ms": 0}, "thresholds.max_p95_latency_ms"),
        (("thresholds",), {"fail_on_critical_tag": "true"}, "thresholds.fail_on_critical_tag"),
        (("thresholds",), {"min_pass_rates": 0.9}, "thresholds.min_pass_rates"),
        (("baseline",), "", "baseline"),
    ],
)
def test_invalid_fields_include_yaml_path(
    tmp_path: Path,
    document: dict[str, Any],
    location: tuple[str | int, ...],
    value: object,
    error_path: str,
) -> None:
    target = document
    for key in location[:-1]:
        target = target[key]
    target[location[-1]] = value

    with pytest.raises(ConfigError) as result:
        load_config(write_config(tmp_path, document))

    assert f"  {error_path}:" in str(result.value)


def test_reports_duplicate_ids_and_unknown_judge_together(
    tmp_path: Path, document: dict[str, Any]
) -> None:
    document["endpoints"].append(deepcopy(document["endpoints"][0]))
    document["cases"].append(deepcopy(document["cases"][0]))
    document["cases"][1]["assert"] = {
        "type": "llm_judge",
        "endpoint": "undeclared",
        "rubric": "评分",
        "min_score": 1,
    }

    with pytest.raises(ConfigError) as result:
        load_config(write_config(tmp_path, document))

    for path in ("endpoints[1].name", "cases[1].id", "cases[1].assert.endpoint"):
        assert f"  {path}:" in str(result.value)


@pytest.mark.parametrize(
    ("content", "message"),
    [
        (b"version: 1\nversion: 2\n", "YAML 字段重复（第 2 行，第 1 列）"),
        (b"version: 1\ndefaults:\n  <<: {timeout_s: 2, timeout_s: 3}\n", "YAML 字段重复（第 3 行"),
        (b"version: 1\nendpoints: [\n", "YAML 格式无效（第 3 行，第 1 列）"),
        (b"version: !unknown 1\n", "YAML 格式无效（第 1 行，第 10 列）"),
        (b"- version: 1\n", "根节点:"),
        (b"", "根节点:"),
        (b"\xff", "须使用 UTF-8 编码"),
    ],
)
def test_invalid_documents(tmp_path: Path, content: bytes, message: str) -> None:
    path = tmp_path / "gate.yaml"
    path.write_bytes(content)

    with pytest.raises(ConfigError, match="gate.yaml") as result:
        load_config(path)

    assert message in str(result.value)


def test_missing_file_reports_path(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="无法读取配置文件 .*missing.yaml"):
        load_config(tmp_path / "missing.yaml")
