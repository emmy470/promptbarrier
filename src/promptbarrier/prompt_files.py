"""Resolve and read prompt files referenced by a gate configuration."""

import stat
from pathlib import Path, PurePosixPath, PureWindowsPath

PROMPT_SUFFIXES = frozenset({".md", ".prompt", ".txt"})
_JUNCTION_TAG = getattr(stat, "IO_REPARSE_TAG_MOUNT_POINT", -1)


class PromptFileError(ValueError):
    """A referenced prompt file is unsafe, unsupported, or unreadable."""


def read_prompt_content(base_dir: Path, reference: str) -> str:
    """Read a UTF-8 prompt below base_dir after checking every path component."""
    parts = _relative_parts(reference)
    root = _resolve_base_dir(base_dir)
    path = root.joinpath(*parts)
    _check_components(root, parts, reference, path)
    try:
        payload = path.read_bytes()
    except OSError as exc:
        raise PromptFileError(
            f"无法读取 content_file {reference!r}（{exc.strerror or type(exc).__name__}）"
        ) from None
    try:
        return payload.decode("utf-8-sig")
    except UnicodeError:
        raise PromptFileError(f"content_file {reference!r} 须使用 UTF-8 编码") from None


def _relative_parts(reference: str) -> tuple[str, ...]:
    if not reference or not reference.strip() or "\x00" in reference:
        raise PromptFileError("content_file 须为非空相对路径")
    if "\\" in reference:
        raise PromptFileError(f"content_file {reference!r} 须使用 / 分隔目录，不能使用反斜杠")

    posix = PurePosixPath(reference)
    windows = PureWindowsPath(reference)
    if posix.is_absolute() or windows.is_absolute() or bool(windows.drive) or windows.root:
        raise PromptFileError(
            f"content_file {reference!r} 须为配置目录内的相对路径，不能是绝对路径"
        )
    if ".." in posix.parts:
        raise PromptFileError(f"content_file {reference!r} 不能使用 .. 越过配置目录")
    if not posix.parts or posix.parts == (".",):
        raise PromptFileError("content_file 须指向配置文件")
    if posix.suffix.lower() not in PROMPT_SUFFIXES:
        raise PromptFileError(f"content_file {reference!r} 仅支持 .md、.txt 或 .prompt 文件")
    return posix.parts


def _resolve_base_dir(base_dir: Path) -> Path:
    try:
        root = base_dir.resolve(strict=True)
    except (OSError, ValueError):
        raise PromptFileError(f"无法解析配置目录 {base_dir}") from None
    if not root.is_dir():
        raise PromptFileError(f"配置目录 {base_dir} 不是目录")
    return root


def _check_components(
    root: Path,
    parts: tuple[str, ...],
    reference: str,
    path: Path,
) -> None:
    current = root
    for index, part in enumerate(parts):
        current /= part
        try:
            metadata = current.lstat()
        except FileNotFoundError:
            raise PromptFileError(f"content_file {reference!r} 指向的文件或目录不存在") from None
        except (OSError, ValueError) as exc:
            detail = (
                exc.strerror if isinstance(exc, OSError) and exc.strerror else type(exc).__name__
            )
            raise PromptFileError(f"无法检查 content_file {reference!r}（{detail}）") from None
        if stat.S_ISLNK(metadata.st_mode) or (
            getattr(metadata, "st_reparse_tag", 0) == _JUNCTION_TAG
        ):
            raise PromptFileError(f"content_file {reference!r} 不得经过符号链接或 Windows 目录联接")
        if index < len(parts) - 1 and not stat.S_ISDIR(metadata.st_mode):
            raise PromptFileError(f"content_file {reference!r} 的目录层级不是目录")
    if not stat.S_ISREG(metadata.st_mode):
        raise PromptFileError(f"content_file {reference!r} 须指向普通文件")
    if path.suffix.lower() not in PROMPT_SUFFIXES:
        raise PromptFileError(f"content_file {reference!r} 仅支持 .md、.txt 或 .prompt 文件")
