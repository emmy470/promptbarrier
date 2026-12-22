# -*- mode: python ; coding: utf-8 -*-

import argparse
import sys
import tomllib
from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files, copy_metadata


spec_dir = Path(SPECPATH).resolve()
project_root = spec_dir.parent
asset_dir = project_root / "src" / "promptbarrier" / "assets"
version = tomllib.loads(
    (project_root / "pyproject.toml").read_text(encoding="utf-8")
)["project"]["version"]
parser = argparse.ArgumentParser()
parser.add_argument("--gui", action="store_true")
gui = parser.parse_args().gui
entry_name = "promptbarrier_gui_entrypoint.py" if gui else "promptbarrier_entrypoint.py"
app_name = "promptbarrier-gui" if gui else "promptbarrier"
bundle_icon = spec_dir / (
    "promptbarrier.ico" if sys.platform == "win32" else "promptbarrier.icns"
)
macos_app = sys.platform == "darwin" and gui
datas = [
    (str(asset_dir), "promptbarrier/assets"),
    *copy_metadata("promptbarrier"),
    *collect_data_files("jsonschema_specifications"),
]
hiddenimports = [
    "promptbarrier.desktop",
    "promptbarrier.gui",
    "promptbarrier.desktop_selftest",
]


def _tcl_tk_binaries() -> list[tuple[str, str]]:
    if not sys.platform.startswith("linux"):
        return []
    library_dirs = [Path(sys.base_prefix) / "lib", Path(sys.prefix) / "lib"]
    found: dict[str, str] = {}
    for directory in library_dirs:
        if not directory.is_dir():
            continue
        for path in sorted(directory.iterdir()):
            name = path.name
            if ".so" not in name or not name.startswith(("libtcl", "libtk")):
                continue
            if not path.is_file() or not path.resolve().is_file():
                continue
            found.setdefault(name, str(path))
    return [(source, ".") for _, source in sorted(found.items())]


a = Analysis(
    [str(spec_dir / entry_name)],
    pathex=[str(project_root / "src")],
    binaries=_tcl_tk_binaries(),
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

if macos_app:
    exe = EXE(
        pyz,
        a.scripts,
        [],
        [("X utf8", None, "OPTION")],
        exclude_binaries=True,
        name=app_name,
        icon=str(bundle_icon),
        debug=False,
        bootloader_ignore_signals=False,
        strip=False,
        upx=False,
        upx_exclude=[],
        console=False,
    )
    collection = COLLECT(
        exe,
        a.binaries,
        a.datas,
        strip=False,
        upx=False,
        upx_exclude=[],
        name="promptbarrier",
    )
    app = BUNDLE(
        collection,
        name="promptbarrier.app",
        icon=str(bundle_icon),
        bundle_identifier="io.github.emmy470.promptbarrier",
        version=version,
        info_plist={
            "CFBundleShortVersionString": version,
            "CFBundleVersion": version,
            "NSHighResolutionCapable": True,
        },
    )
else:
    exe = EXE(
        pyz,
        a.scripts,
        a.binaries,
        a.datas,
        [("X utf8", None, "OPTION")],
        name=app_name,
        icon=str(spec_dir / "promptbarrier.ico") if sys.platform == "win32" else None,
        debug=False,
        bootloader_ignore_signals=False,
        strip=False,
        upx=False,
        upx_exclude=[],
        runtime_tmpdir=None,
        console=not gui or sys.platform != "win32",
    )
