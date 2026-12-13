"""Load a local YAML document and report errors using its field names."""

from pathlib import Path

import yaml
from pydantic import ValidationError
from pydantic_core import ErrorDetails
from yaml.error import MarkedYAMLError
from yaml.nodes import MappingNode, ScalarNode

from promptbarrier.models import GateConfig


class ConfigError(ValueError):
    """The gate configuration could not be read or validated."""


class _DuplicateKeyError(MarkedYAMLError):
    pass


class _GateLoader(yaml.SafeLoader):
    def __init__(self, stream: str) -> None:
        super().__init__(stream)
        self._checked_mappings: set[MappingNode] = set()

    def flatten_mapping(self, node: MappingNode) -> None:
        if node not in self._checked_mappings:
            keys: set[tuple[str, str]] = set()
            for key_node, _ in node.value:
                if isinstance(key_node, ScalarNode):
                    key = (key_node.tag, key_node.value)
                    if key in keys:
                        raise _DuplicateKeyError(problem_mark=key_node.start_mark)
                    keys.add(key)
            self._checked_mappings.add(node)

        super().flatten_mapping(node)


def load_config(path: str | Path = "gate.yaml") -> GateConfig:
    """Read a UTF-8 gate file and return its validated configuration."""
    source = Path(path)
    try:
        text = source.read_text(encoding="utf-8-sig")
    except UnicodeError:
        raise ConfigError(f"配置文件 {source} 须使用 UTF-8 编码") from None
    except OSError as exc:
        raise ConfigError(
            f"无法读取配置文件 {source}（{exc.strerror or type(exc).__name__}）"
        ) from None

    try:
        document: object = yaml.load(text, Loader=_GateLoader)
    except MarkedYAMLError as exc:
        reason = "YAML 字段重复" if isinstance(exc, _DuplicateKeyError) else "YAML 格式无效"
        mark = exc.problem_mark
        position = f"（第 {mark.line + 1} 行，第 {mark.column + 1} 列）" if mark else ""
        raise ConfigError(f"配置文件 {source} 的{reason}{position}") from None
    except (yaml.YAMLError, RecursionError):
        raise ConfigError(f"配置文件 {source} 的 YAML 格式无效") from None

    try:
        try:
            base_dir = source.parent.resolve(strict=True)
        except (OSError, ValueError):
            raise ConfigError(f"无法解析配置文件 {source} 所在目录") from None
        return GateConfig.model_validate(document, context={"content_base_dir": base_dir})
    except ValidationError as exc:
        details = "\n".join(
            format_validation_issue(issue)
            for issue in exc.errors(include_url=False, include_context=False, include_input=False)
        )
        raise ConfigError(f"配置文件 {source} 校验失败\n{details}") from None


def format_validation_issue(issue: ErrorDetails) -> str:
    location = issue["loc"]
    message = issue["msg"].removeprefix("Value error, ")
    if issue["type"] in {"union_tag_not_found", "union_tag_invalid"}:
        location = (*location, "type")
        message = "请填写有效的断言类型"
    elif len(location) > 4 and location[0] == "cases" and location[2] == "assert":
        # Pydantic inserts the union discriminator in this location, outside the YAML keys.
        location = (*location[:3], *location[4:])

    location_text = ""
    for part in location:
        location_text += f"[{part}]" if isinstance(part, int) else f".{part}"
    return f"  {location_text.lstrip('.') or '根节点'}: {message}"
