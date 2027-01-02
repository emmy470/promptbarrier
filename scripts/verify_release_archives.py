"""Download, checksum, extract, and smoke-test the release archives for one platform."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import shutil
import subprocess
import sys
import tarfile
import time
import urllib.request
import zipfile
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REPOSITORY = "emmy470/promptbarrier"
SYSTEM_TARGETS = {"Windows": "windows", "Linux": "linux", "Darwin": "macos"}
ARCHITECTURE_TARGETS = {"x86_64": "x64", "amd64": "x64", "arm64": "arm64", "aarch64": "arm64"}


def _target() -> str:
    system = SYSTEM_TARGETS.get(platform.system())
    architecture = ARCHITECTURE_TARGETS.get(platform.machine().lower())
    if system is None or architecture is None:
        raise RuntimeError(f"unsupported platform: {platform.system()} {platform.machine()}")
    return f"{system}-{architecture}"


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _download(url: str, destination: Path, *, timeout: int = 180) -> None:
    request = urllib.request.Request(url, headers={"User-Agent": "promptbarrier-release-verify"})
    last_error: Exception | None = None
    for attempt in range(3):
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                destination.write_bytes(response.read())
            return
        except Exception as exc:  # pragma: no cover - network failure path
            last_error = exc
            time.sleep(2 + attempt * 2)
    raise RuntimeError(f"failed to download {url}: {last_error}")


def _parse_checksums(path: Path) -> dict[str, str]:
    checksums: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        parts = line.split()
        if len(parts) == 2:
            checksums[parts[1].lstrip("*")] = parts[0].lower()
    return checksums


def _safe_members(names: list[str], root: Path) -> None:
    resolved_root = root.resolve()
    for name in names:
        normalized = name.replace("\\", "/")
        if normalized.startswith("/") or (len(normalized) > 1 and normalized[1] == ":"):
            raise RuntimeError(f"absolute archive member: {name}")
        destination = (root / normalized).resolve()
        if resolved_root not in (destination, *destination.parents):
            raise RuntimeError(f"archive member escapes destination: {name}")


def _extract_zip(archive: Path, destination: Path) -> dict[str, int]:
    with zipfile.ZipFile(archive) as bundle:
        bad = bundle.testzip()
        if bad is not None:
            raise RuntimeError(f"zip CRC failure in {archive.name}: {bad}")
        names = bundle.namelist()
        _safe_members(names, destination)
        bundle.extractall(destination)
    return {"entries": len(names), "symlinks": 0}


def _extract_tar(archive: Path, destination: Path) -> dict[str, int]:
    symlinks = 0
    with tarfile.open(archive) as bundle:
        members = bundle.getmembers()
        names = [member.name for member in members]
        _safe_members(names, destination)
        for member in members:
            if member.issym() or member.islnk():
                symlinks += 1
        bundle.extractall(destination, filter="data")
    return {"entries": len(names), "symlinks": symlinks}


def _runtime_env() -> dict[str, str]:
    env = {
        key: value
        for key, value in os.environ.items()
        if key
        not in {
            "PYTHONPATH",
            "PYTHONHOME",
            "VIRTUAL_ENV",
            "LD_LIBRARY_PATH",
            "DYLD_LIBRARY_PATH",
        }
    }
    env["NO_PROXY"] = "127.0.0.1,localhost"
    env.setdefault("PYTHONIOENCODING", "utf-8")
    return env


def _run(
    label: str,
    command: list[str],
    *,
    cwd: Path,
    env: dict[str, str],
    timeout: int = 240,
) -> tuple[dict[str, object], subprocess.CompletedProcess[str]]:
    result = subprocess.run(
        command,
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
        timeout=timeout,
    )
    record: dict[str, object] = {
        "label": label,
        "command": command,
        "exit_code": result.returncode,
        "stdout": (result.stdout or "").strip()[-2000:],
        "stderr": (result.stderr or "").strip()[-2000:],
    }
    if result.returncode != 0:
        raise RuntimeError(
            f"{label} failed with exit code {result.returncode}\n"
            f"stdout:\n{record['stdout']}\nstderr:\n{record['stderr']}"
        )
    return record, result


def _verify_archive(
    target: str,
    tag: str,
    version: str,
    archive_name: str,
    work_dir: Path,
    checksums: dict[str, str],
) -> tuple[dict[str, object], Path]:
    archive = work_dir / "archives" / archive_name
    extracted_root = (
        work_dir / "extracted" / archive_name.replace(".tar.gz", "").replace(".zip", "")
    )
    archive.parent.mkdir(parents=True, exist_ok=True)
    if extracted_root.exists():
        shutil.rmtree(extracted_root)
    extracted_root.mkdir(parents=True, exist_ok=True)

    url = f"https://github.com/{REPOSITORY}/releases/download/{tag}/{archive_name}"
    _download(url, archive)
    actual = _sha256(archive)
    expected = checksums.get(archive_name)
    if expected is None:
        raise RuntimeError(f"{archive_name} is missing from SHA256SUMS.txt")
    if actual != expected:
        raise RuntimeError(f"SHA-256 mismatch for {archive_name}: {actual} != {expected}")

    if archive_name.endswith(".zip"):
        stats = _extract_zip(archive, extracted_root)
    else:
        stats = _extract_tar(archive, extracted_root)

    files = [path for path in extracted_root.rglob("*") if path.is_file()]
    record: dict[str, object] = {
        "archive": archive_name,
        "url": url,
        "bytes": archive.stat().st_size,
        "sha256": actual,
        "expected_sha256": expected,
        "sha256_match": True,
        "entries": stats["entries"],
        "symlinks": stats["symlinks"],
        "files": len(files),
        "extracted_bytes": sum(path.stat().st_size for path in files),
    }
    return record, extracted_root


def _find_binary(extracted: Path, pattern: str) -> Path:
    binary = next(extracted.rglob(pattern))
    if not binary.is_file():
        raise RuntimeError(f"expected binary was not found: {pattern} under {extracted}")
    if platform.system() != "Windows" and not os.access(binary, os.X_OK):
        raise RuntimeError(f"binary is not executable: {binary}")
    return binary


def _resolve_cli(extracted: Path) -> Path:
    pattern = "promptbarrier.exe" if platform.system() == "Windows" else "promptbarrier"
    return _find_binary(extracted, pattern)


def _resolve_gui(target: str, extracted: Path) -> Path:
    if target.startswith("windows-"):
        pattern = "promptbarrier-gui.exe"
    elif target.startswith("linux-"):
        pattern = "promptbarrier-gui"
    else:
        pattern = "promptbarrier.app/Contents/MacOS/promptbarrier-gui"
    return _find_binary(extracted, pattern)


def _smoke_cli(version: str, cli: Path, env: dict[str, str]) -> list[dict[str, object]]:
    records: list[dict[str, object]] = []
    record, result = _run("cli --version", [str(cli), "--version"], cwd=cli.parent, env=env)
    if result.stdout.strip() != f"promptbarrier {version}":
        raise RuntimeError(f"unexpected CLI version output: {result.stdout!r}")
    records.append(record)

    record, result = _run(
        "cli demo --format json",
        [str(cli), "demo", "--format", "json"],
        cwd=cli.parent,
        env=env,
    )
    report = json.loads(result.stdout)
    summary = report.get("summary", {})
    if report.get("synthetic") is not True or summary.get("exit_codes") != [0, 1, 0]:
        raise RuntimeError(f"unexpected demo summary: {summary!r}")
    record["summary"] = summary
    record.pop("stdout", None)
    records.append(record)
    return records


def _smoke_gui(
    target: str,
    version: str,
    gui: Path,
    env: dict[str, str],
) -> list[dict[str, object]]:
    records: list[dict[str, object]] = []
    prefix: list[str] = []
    if target.startswith("linux-") and not os.environ.get("DISPLAY"):
        xvfb = shutil.which("xvfb-run")
        if xvfb is None:
            raise RuntimeError("Linux GUI verification requires xvfb-run")
        prefix = [xvfb, "-a"]

    record, result = _run(
        "gui --version", [*prefix, str(gui), "--version"], cwd=gui.parent, env=env
    )
    if result.stdout.strip() != f"promptbarrier {version}":
        raise RuntimeError(f"unexpected GUI version output: {result.stdout!r}")
    records.append(record)

    record, result = _run(
        "gui --check-runtime",
        [*prefix, str(gui), "--check-runtime"],
        cwd=gui.parent,
        env=env,
    )
    if "Tkinter" not in result.stdout:
        raise RuntimeError(f"unexpected runtime output: {result.stdout!r}")
    records.append(record)

    record, result = _run(
        "gui --self-test",
        [*prefix, str(gui), "--self-test"],
        cwd=gui.parent,
        env=env,
        timeout=300,
    )
    if "桌面流程自检通过" not in result.stdout:
        raise RuntimeError(f"unexpected GUI self-test output: {result.stdout!r}")
    records.append(record)
    return records


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--target", required=True, help="runner platform and architecture")
    parser.add_argument("--tag", default="v0.9.1", help="release tag to verify")
    parser.add_argument("--version", dest="version", default="0.9.1", help="package version")
    parser.add_argument("--work-dir", type=Path, required=True)
    parser.add_argument("--output", type=Path, help="JSON report path")
    parser.add_argument(
        "--download-only",
        action="store_true",
        help="download and extract archives without running platform binaries",
    )
    args = parser.parse_args()

    actual = _target()
    if args.target != actual:
        parser.error(f"runner platform {actual} does not match {args.target}")

    work_dir = args.work_dir.resolve()
    work_dir.mkdir(parents=True, exist_ok=True)
    output = (args.output or work_dir / "archive-verification.json").resolve()
    output.parent.mkdir(parents=True, exist_ok=True)

    checksums_path = work_dir / "archives" / "SHA256SUMS.txt"
    checksums_path.parent.mkdir(parents=True, exist_ok=True)
    sums_url = f"https://github.com/{REPOSITORY}/releases/download/{args.tag}/SHA256SUMS.txt"
    _download(sums_url, checksums_path)
    checksums = _parse_checksums(checksums_path)

    extension = "zip" if args.target.startswith("windows-") else "tar.gz"
    names = [
        f"promptbarrier-{args.version}-{args.target}.{extension}",
        f"promptbarrier-{args.version}-{args.target}-gui.{extension}",
    ]
    archives: list[dict[str, object]] = []
    commands: list[dict[str, object]] = []
    env = _runtime_env()
    for index, name in enumerate(names):
        archive_record, extracted = _verify_archive(
            args.target, args.tag, args.version, name, work_dir, checksums
        )
        archive_record["license"] = (extracted / "LICENSE").is_file()
        archive_record["dependency_licenses"] = (extracted / "licenses" / "Python.txt").is_file()
        if index == 0:
            cli = _resolve_cli(extracted)
            archive_record["cli"] = str(cli.relative_to(extracted))
            if not args.download_only:
                commands.extend(_smoke_cli(args.version, cli, env))
        else:
            gui = _resolve_gui(args.target, extracted)
            archive_record["gui"] = str(gui.relative_to(extracted))
            if not args.download_only:
                commands.extend(_smoke_gui(args.target, args.version, gui, env))
        archives.append(archive_record)
        print(f"verified {name}: {archive_record['sha256'][:12]} files={archive_record['files']}")

    manifest = {
        "schema": "promptbarrier.archive-verification/v1",
        "verified_at": datetime.now(UTC).replace(microsecond=0).isoformat(),
        "target": args.target,
        "tag": args.tag,
        "version": args.version,
        "platform": platform.platform(),
        "machine": platform.machine(),
        "archives": archives,
        "commands": commands,
    }
    output.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"verification report written to {output}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
