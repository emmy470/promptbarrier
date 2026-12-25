"""Generate a version 1 gate skeleton from local prompt files."""

import re
import stat
from collections.abc import Mapping
from contextlib import suppress
from pathlib import Path

import yaml
from yaml.nodes import ScalarNode

from promptbarrier.config import ConfigError
from promptbarrier.prompt_files import PROMPT_SUFFIXES

_VARIABLE = re.compile(r"(?<![\\{])\{\{[ \t]*([a-zA-Z_][a-zA-Z0-9_]*)[ \t]*\}\}(?!\})")
_JUNCTION_TAG = getattr(stat, "IO_REPARSE_TAG_MOUNT_POINT", -1)
_HEADER = (
    "# 填写模型端点，并在 messages 中把变量替换为测试值。\n"
    "# 为每条用例填写断言后，执行 promptbarrier run。\n"
)


class _PromptText(str):
    pass


class _GateDumper(yaml.SafeDumper):
    pass


def _represent_prompt(dumper: yaml.SafeDumper, value: str) -> ScalarNode:
    return dumper.represent_scalar("tag:yaml.org,2002:str", value, style="|")


_GateDumper.add_representer(_PromptText, _represent_prompt)


def init_config(prompt_dir: Path, output: Path, *, use_file_references: bool = False) -> int:
    """Write a new skeleton and return how many cases were generated."""
    prompt_paths = _prompt_paths(prompt_dir)
    reference_root = _reference_root(output.parent, prompt_dir) if use_file_references else None
    cases = []
    for path in prompt_paths:
        text = _read_prompt(path)
        if not text.strip():
            continue
        case: dict[str, object] = {"id": path.relative_to(prompt_dir).as_posix()}
        variables = detect_variables(text)
        if variables:
            case["description"] = f"待填写变量 {'、'.join(variables)}"
        message: dict[str, object] = {"role": "user"}
        if reference_root is None:
            message["content"] = _PromptText(text)
        else:
            message["content_file"] = _relative_reference(reference_root, path)
        case["input"] = {"messages": [message]}
        case["assert"] = {"type": "contains", "value": None}
        cases.append(case)

    if not cases:
        raise ConfigError(f"提示词目录 {prompt_dir} 中没有非空的 .md、.txt 或 .prompt 文件")

    document = {
        "version": 1,
        "endpoints": [
            {
                "name": "local",
                "provider": "openai-compatible",
                "base_url": "http://127.0.0.1:8080/v1",
                "model": None,
            }
        ],
        "cases": cases,
    }
    payload = dump_config_yaml(document, header=_HEADER)
    _write_new_config(output, payload)
    return len(cases)


def detect_variables(text: str) -> list[str]:
    """Return simple template variables in first-seen order."""
    return list(dict.fromkeys(_VARIABLE.findall(text)))


def substitute_variables(text: str, values: Mapping[str, str]) -> str:
    """Replace recognized simple variables while preserving escaped/complex templates."""

    def replace(match: re.Match[str]) -> str:
        name = match.group(1)
        if name not in values:
            raise ConfigError(f"缺少变量 {name} 的测试值")
        return values[name]

    return _VARIABLE.sub(replace, text)


def prompt_literal(text: str) -> str:
    """Mark inline prompt text for YAML block-scalar output."""
    return _PromptText(text)


def dump_config_yaml(document: dict[str, object], *, header: str) -> str:
    """Serialize a gate document using PromptBarrier's YAML conventions."""
    return header + yaml.dump(
        document,
        Dumper=_GateDumper,
        allow_unicode=True,
        sort_keys=False,
    )


def read_prompt_text(path: Path) -> str:
    """Read one supported prompt file after checking type, link, and UTF-8 safety."""
    candidate = Path(path)
    if candidate.suffix.lower() not in PROMPT_SUFFIXES:
        raise ConfigError(f"提示词文件 {candidate} 仅支持 .md、.txt 或 .prompt")
    try:
        metadata = candidate.lstat()
    except OSError:
        raise ConfigError(f"无法读取提示词文件 {candidate}") from None
    if stat.S_ISLNK(metadata.st_mode) or (getattr(metadata, "st_reparse_tag", 0) == _JUNCTION_TAG):
        raise ConfigError(f"提示词文件 {candidate} 不能是符号链接或 Windows 目录联接")
    if not stat.S_ISREG(metadata.st_mode):
        raise ConfigError(f"提示词文件 {candidate} 须为普通文件")
    return _read_prompt(candidate)


def _prompt_paths(root: Path) -> list[Path]:
    directories = [root]
    prompts = []
    try:
        while directories:
            for path in directories.pop().iterdir():
                metadata = path.lstat()
                if (
                    stat.S_ISLNK(metadata.st_mode)
                    or getattr(metadata, "st_reparse_tag", 0) == _JUNCTION_TAG
                ):
                    continue
                if stat.S_ISDIR(metadata.st_mode):
                    directories.append(path)
                elif stat.S_ISREG(metadata.st_mode) and path.suffix.lower() in PROMPT_SUFFIXES:
                    prompts.append(path)
    except (OSError, ValueError) as exc:
        location = exc.filename if isinstance(exc, OSError) and exc.filename else root
        raise ConfigError(f"无法扫描提示词目录 {location}") from None
    return sorted(prompts, key=lambda path: path.relative_to(root).as_posix())


def _reference_root(output_dir: Path, prompt_dir: Path) -> Path:
    try:
        root = output_dir.resolve(strict=True)
    except (OSError, ValueError):
        raise ConfigError(f"无法解析输出目录 {output_dir}") from None
    if not root.is_dir():
        raise ConfigError(f"输出目录 {output_dir} 不是目录")
    try:
        prompts = prompt_dir.resolve(strict=True)
    except (OSError, ValueError):
        raise ConfigError(f"无法解析提示词目录 {prompt_dir}") from None
    if not prompts.is_relative_to(root):
        raise ConfigError(
            "--file-references 要求提示词目录位于输出配置目录或其子目录中，"
            f"当前提示词目录 {prompt_dir} 不在 {output_dir} 内"
        )
    return root


def _relative_reference(root: Path, path: Path) -> str:
    try:
        resolved = path.resolve(strict=True)
        return resolved.relative_to(root).as_posix()
    except (OSError, ValueError):
        raise ConfigError(f"无法生成提示词文件 {path} 的安全相对路径") from None


def _read_prompt(path: Path) -> str:
    try:
        return path.read_bytes().decode("utf-8-sig")
    except UnicodeError:
        raise ConfigError(f"提示词文件 {path} 须使用 UTF-8 编码") from None
    except OSError:
        raise ConfigError(f"无法读取提示词文件 {path}") from None


def _write_new_config(output: Path, payload: str) -> None:
    write_new_config(output, payload, existence_hint="请用 --output 指定其他路径")


def write_new_config(
    output: Path,
    payload: str,
    *,
    existence_hint: str = "请选择其他路径",
) -> None:
    """Create a new UTF-8 YAML file without overwriting an existing file."""
    try:
        stream = output.open("x", encoding="utf-8", newline="\n")
    except FileExistsError:
        raise ConfigError(f"输出文件 {output} 已存在，{existence_hint}") from None
    except (OSError, ValueError):
        raise ConfigError(f"无法创建配置文件 {output}") from None

    try:
        with stream:
            stream.write(payload)
    except (OSError, UnicodeError):
        with suppress(OSError):
            output.unlink()
        raise ConfigError(f"无法写入配置文件 {output}") from None
