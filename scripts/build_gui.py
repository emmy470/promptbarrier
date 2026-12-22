"""Build and smoke-test the standalone desktop application for this platform."""

import argparse
import os
import platform
import shutil
import subprocess
import sys
import sysconfig
import tempfile
import tomllib
from importlib.metadata import distributions
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--target", required=True, help="Runner platform and architecture")
    parser.add_argument("--output-dir", type=Path, default=ROOT / "dist")
    args = parser.parse_args()

    operating_system = {"Windows": "windows", "Linux": "linux", "Darwin": "macos"}
    architectures = {"x86_64": "x64", "amd64": "x64", "arm64": "arm64", "aarch64": "arm64"}
    system = operating_system.get(platform.system())
    architecture = architectures.get(platform.machine().lower())
    target = f"{system}-{architecture}"
    if args.target != target or system is None or architecture is None:
        parser.error(f"runner platform {target} does not match {args.target}")

    version = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"][
        "version"
    ]
    output_dir = args.output_dir.resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="build-gui-", dir=output_dir) as directory:
        build = Path(directory)
        payload = build / "payload"
        payload.mkdir()
        env = {**os.environ, "PYINSTALLER_CONFIG_DIR": str(build / "cache")}
        subprocess.run(
            [
                sys.executable,
                "-m",
                "PyInstaller",
                "--noconfirm",
                "--clean",
                "--distpath",
                str(payload),
                "--workpath",
                str(build / "work"),
                str(ROOT / "packaging" / "promptbarrier.spec"),
                "--",
                "--gui",
            ],
            cwd=ROOT,
            env=env,
            check=True,
        )

        archive_root = build / "archive"
        archive_root.mkdir()
        if system == "macos":
            app = payload / "promptbarrier.app"
            binary = app / "Contents" / "MacOS" / "promptbarrier-gui"
            if not app.is_dir() or not binary.is_file():
                raise RuntimeError(f"macOS app bundle was not produced at {app}")
            verify_gui(binary, version, system, build, env)
            shutil.move(str(app), str(archive_root / "promptbarrier.app"))
        else:
            binary = payload / (
                "promptbarrier-gui.exe" if system == "windows" else "promptbarrier-gui"
            )
            if not binary.is_file():
                raise RuntimeError(f"GUI executable was not produced at {binary}")
            verify_gui(binary, version, system, build, env)
            if system == "linux":
                binary.chmod(0o755)
            shutil.move(str(binary), str(archive_root / binary.name))

        shutil.copyfile(ROOT / "LICENSE", archive_root / "LICENSE")
        copy_dependency_licenses(archive_root / "licenses")
        asset = shutil.make_archive(
            str(output_dir / f"promptbarrier-{version}-{target}-gui"),
            "zip" if system == "windows" else "gztar",
            root_dir=archive_root,
        )
        print(f"Built and verified {asset}", flush=True)


def verify_gui(
    binary: Path,
    version: str,
    system: str | None,
    work: Path,
    env: dict[str, str],
) -> None:
    runtime_env = {
        key: value
        for key, value in env.items()
        if key
        not in {
            "PYTHONPATH",
            "PYTHONHOME",
            "VIRTUAL_ENV",
            "LD_LIBRARY_PATH",
            "DYLD_LIBRARY_PATH",
        }
    }
    runtime_env["NO_PROXY"] = "127.0.0.1,localhost"

    def run(*args: str) -> subprocess.CompletedProcess[str]:
        command = [str(binary), *args]
        if system == "linux" and not os.environ.get("DISPLAY"):
            xvfb = shutil.which("xvfb-run")
            if xvfb is None:
                raise RuntimeError("Linux GUI verification requires xvfb-run")
            command = [xvfb, "-a", *command]
        return subprocess.run(
            command,
            cwd=work,
            env=runtime_env,
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            check=False,
            timeout=180,
        )

    version_result = run("--version")
    output = version_result.stdout or ""
    if version_result.returncode != 0:
        raise RuntimeError(
            f"GUI --version returned {version_result.returncode}\n{output}\n{version_result.stderr}"
        )
    if output.strip() and output.strip() != f"promptbarrier {version}":
        raise RuntimeError(f"GUI version output differs: {output!r}")

    runtime_result = run("--check-runtime")
    runtime_output = runtime_result.stdout or ""
    if runtime_result.returncode != 0:
        raise RuntimeError(
            f"GUI --check-runtime returned {runtime_result.returncode}\n"
            f"{runtime_output}\n{runtime_result.stderr}"
        )
    if runtime_output.strip() and "Tkinter" not in runtime_output:
        raise RuntimeError(f"Unexpected GUI runtime output: {runtime_output!r}")

    selftest_result = run("--self-test")
    selftest_output = selftest_result.stdout or ""
    if selftest_result.returncode != 0:
        raise RuntimeError(
            f"GUI --self-test returned {selftest_result.returncode}\n"
            f"{selftest_output}\n{selftest_result.stderr}"
        )
    print("GUI runtime and desktop self-test passed", flush=True)


def copy_dependency_licenses(directory: Path) -> None:
    directory.mkdir()
    python_licenses = [
        Path(sys.base_prefix) / "LICENSE.txt",
        Path(sysconfig.get_path("stdlib")) / "LICENSE.txt",
    ]
    python_license = next((path for path in python_licenses if path.is_file()), None)
    if python_license is None:
        raise RuntimeError("The Python distribution is missing its license file")
    shutil.copyfile(python_license, directory / "Python.txt")

    for distribution in distributions():
        name = distribution.metadata["Name"]
        if name == "promptbarrier":
            continue
        for entry in distribution.files or ():
            if entry.parts[0].endswith(".dist-info") and entry.name.upper().startswith(
                ("LICENSE", "COPYING", "NOTICE")
            ):
                target = directory.joinpath(name, *entry.parts[1:])
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(distribution.locate_file(entry), target)


if __name__ == "__main__":
    main()
