"""Load a local YAML document and report errors using its field names."""

from pathlib import Path

import yaml
from pydantic import ValidationError
from pydantic_core import ErrorDetails
from yaml.error import MarkedYAMLError
from yaml.nodes import MappingNode, ScalarNode

from promptbarrier.models import ASSERTION_TYPES, GateConfig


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
        details = "\n".join(format_validation_issue(issue) for issue in _reportable_errors(exc))
        raise ConfigError(f"配置文件 {source} 校验失败\n{details}") from None


def format_validation_issue(issue: ErrorDetails) -> str:
    location = issue["loc"]
    message = issue["msg"].removeprefix("Value error, ")
    is_assertion_type_error = issue["type"] in _UNION_TAG_ERRORS or (
        issue["type"] == "literal_error" and _is_assertion_location(location)
    )
    if is_assertion_type_error:
        message = "请填写有效的断言类型"
        # Pydantic inserts union labels into the location; keep the YAML path only.
        if _is_assertion_location(location):
            location = (*location[:3], *_real_assertion_parts(location[3:]), "type")
        else:
            location = (*location, "type")
    else:
        location = _strip_assertion_parts(location)

    location_text = ""
    for part in location:
        location_text += f"[{part}]" if isinstance(part, int) else f".{part}"
    return f"  {location_text.lstrip('.') or '根节点'}: {message}"


_UNION_TAG_ERRORS = frozenset({"union_tag_not_found", "union_tag_invalid"})
_UNION_BRANCH_NOISE = frozenset({"model_attributes_type", "list_type"})


def _reportable_errors(exc: ValidationError) -> list[ErrorDetails]:
    """Drop branch noise caused by accepting either one assertion or a list."""
    errors: list[ErrorDetails] = list(
        exc.errors(include_url=False, include_context=False, include_input=False)
    )
    assertion_errors = [error for error in errors if _is_assertion_location(error["loc"])]
    if not assertion_errors:
        return errors

    strong_errors = [
        error for error in assertion_errors if error["type"] not in _UNION_BRANCH_NOISE
    ]
    list_item_errors = [
        error for error in assertion_errors if _has_assertion_list_index(error["loc"])
    ]

    def is_branch_noise(error: ErrorDetails) -> bool:
        if error not in assertion_errors or error["type"] not in _UNION_BRANCH_NOISE:
            return False
        location = error["loc"]
        if _has_generated_list_part(location):
            # The input is a single assertion object, not a list.
            return bool(strong_errors) and not _has_assertion_list_index(location)
        # The input is a list; suppress the failed single-object branch unless
        # neither branch accepted any part of the value.
        return bool(strong_errors or list_item_errors)

    return [error for error in errors if not is_branch_noise(error)]


def _is_assertion_location(location: tuple[str | int, ...]) -> bool:
    return bool(
        location and location[0] == "cases" and len(location) > 2 and location[2] == "assert"
    )


def _has_generated_list_part(location: tuple[str | int, ...]) -> bool:
    return any(_is_generated_list_part(part) for part in location)


def _has_assertion_list_index(location: tuple[str | int, ...]) -> bool:
    for index, part in enumerate(location):
        if _is_generated_list_part(part):
            return any(isinstance(following, int) for following in location[index + 1 :])
    return False


def _strip_assertion_parts(location: tuple[str | int, ...]) -> tuple[str | int, ...]:
    if not _is_assertion_location(location):
        return location
    return (*location[:3], *_real_assertion_parts(location[3:]))


def _real_assertion_parts(parts: tuple[str | int, ...]) -> tuple[str | int, ...]:
    real: list[str | int] = []
    for index, part in enumerate(parts):
        if _is_generated_union_part(part):
            continue
        if (
            isinstance(part, str)
            and part in ASSERTION_TYPES
            and _assertion_discriminator_at(parts, index)
        ):
            continue
        real.append(part)
    return tuple(real)


def _assertion_discriminator_at(parts: tuple[str | int, ...], index: int) -> bool:
    if index == 0:
        return False
    previous = parts[index - 1]
    if _is_generated_union_part(previous):
        return True
    if not isinstance(previous, int):
        return False
    # A list index followed by a discriminator tag, e.g.
    # ("assert", "list[...]", 0, "exact", "value").
    return index >= 2 and _is_generated_union_part(parts[index - 2])


def _is_generated_union_part(part: str | int) -> bool:
    return isinstance(part, str) and (
        part.startswith("tagged-union[") or _is_generated_list_part(part)
    )


def _is_generated_list_part(part: str | int) -> bool:
    return isinstance(part, str) and part.startswith("list[")
