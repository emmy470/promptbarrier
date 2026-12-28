"""UTF-8 writes shared by configurations, evaluation reports and baselines."""

import os
from contextlib import suppress
from pathlib import Path
from tempfile import NamedTemporaryFile

from promptbarrier.config import ConfigError


def replace_text(target: Path, payload: str) -> None:
    """Publish a complete file, even when several runs finish at the same time."""
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary_path: Path | None = None
    try:
        with NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            newline="\n",
            dir=target.parent,
            prefix=f".{target.name}.",
            suffix=".tmp",
            delete=False,
        ) as stream:
            temporary_path = Path(stream.name)
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary_path, target)
        temporary_path = None
    finally:
        if temporary_path is not None:
            with suppress(OSError):
                temporary_path.unlink(missing_ok=True)


def write_new_text(output: Path, payload: str, *, kind: str, existence_hint: str) -> None:
    """Create a new file exclusively and remove incomplete writes."""
    try:
        stream = output.open("x", encoding="utf-8", newline="\n")
    except FileExistsError:
        raise ConfigError(f"输出文件 {output} 已存在，{existence_hint}") from None
    except (OSError, ValueError):
        raise ConfigError(f"无法创建{kind}文件 {output}") from None

    try:
        with stream:
            stream.write(payload)
    except (OSError, UnicodeError):
        with suppress(OSError):
            output.unlink()
        raise ConfigError(f"无法写入{kind}文件 {output}") from None
