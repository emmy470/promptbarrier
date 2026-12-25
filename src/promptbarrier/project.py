"""Create a validated version 1 gate configuration from one prompt file."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

from pydantic import ValidationError

from promptbarrier.config import ConfigError, format_validation_issue
from promptbarrier.models import GateConfig
from promptbarrier.scaffold import (
    detect_variables,
    dump_config_yaml,
    prompt_literal,
    read_prompt_text,
    substitute_variables,
    write_new_config,
)

_ENV_NAME = re.compile(r"^[a-zA-Z_][a-zA-Z0-9_]*$")
_PROJECT_HEADER = (
    "# 由 PromptBarrier 桌面端生成，提示词已保存为内联快照。\n"
    "# 修改原始提示词后，请重新创建或直接编辑 gate.yaml。\n"
)


@dataclass(frozen=True)
class ProjectRequest:
    """User-provided inputs for a first-case GUI project."""

    prompt_path: Path
    output_path: Path
    base_url: str
    model: str
    api_key_env: str = ""
    variable_values: Mapping[str, str] = field(default_factory=dict)
    expected_text: str = ""


@dataclass(frozen=True)
class CreatedProject:
    """Details returned after a new gate configuration has been written."""

    config_path: Path
    case_id: str
    variables: tuple[str, ...]
    api_key_env: str | None


def build_project(request: ProjectRequest) -> tuple[dict[str, object], CreatedProject]:
    """Render and preflight a project document without touching the output path."""
    prompt_text = read_prompt_text(request.prompt_path)
    if not prompt_text.strip():
        raise ConfigError(f"提示词文件 {request.prompt_path} 不能为空")

    variables = detect_variables(prompt_text)
    missing = [name for name in variables if not request.variable_values.get(name, "").strip()]
    if missing:
        raise ConfigError(f"请填写变量 {'、'.join(missing)} 的测试值")

    expected_text = request.expected_text
    if not expected_text.strip():
        raise ConfigError("请填写 contains 断言预期文本")
    base_url = request.base_url.strip()
    if not base_url:
        raise ConfigError("请填写模型端点 base_url")
    model = request.model.strip()
    if not model:
        raise ConfigError("请填写模型名称")
    api_key_env = request.api_key_env.strip() or None
    if api_key_env is not None and not _ENV_NAME.fullmatch(api_key_env):
        raise ConfigError("密钥环境变量名须以字母或下划线开头，且仅包含字母、数字和下划线")

    replacements = {name: request.variable_values[name] for name in variables}
    rendered = substitute_variables(prompt_text, replacements)
    case_id = request.prompt_path.name
    endpoint: dict[str, object] = {
        "name": "local",
        "provider": "openai-compatible",
        "base_url": base_url,
        "model": model,
    }
    if api_key_env is not None:
        endpoint["api_key_env"] = api_key_env

    document: dict[str, object] = {
        "version": 1,
        "endpoints": [endpoint],
        "cases": [
            {
                "id": case_id,
                "input": {
                    "messages": [
                        {
                            "role": "user",
                            "content": prompt_literal(rendered),
                        }
                    ]
                },
                "assert": {"type": "contains", "value": expected_text},
            }
        ],
    }
    try:
        GateConfig.model_validate(document)
    except ValidationError as exc:
        details = "\n".join(
            format_validation_issue(issue)
            for issue in exc.errors(include_url=False, include_context=False, include_input=False)
        )
        raise ConfigError(f"新建项目配置预检失败\n{details}") from None

    return document, CreatedProject(
        config_path=request.output_path,
        case_id=case_id,
        variables=tuple(variables),
        api_key_env=api_key_env,
    )


def create_project(request: ProjectRequest) -> CreatedProject:
    """Preflight and save a new project without overwriting an existing file."""
    document, created = build_project(request)
    payload = dump_config_yaml(document, header=_PROJECT_HEADER)
    write_new_config(request.output_path, payload)
    return created
