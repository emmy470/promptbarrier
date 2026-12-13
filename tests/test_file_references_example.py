import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "examples" / "file-references" / "run_mock.py"


def test_file_references_example_runs_end_to_end(tmp_path: Path) -> None:
    result = subprocess.run(
        [sys.executable, "-I", "-X", "utf8", str(SCRIPT)],
        cwd=tmp_path,
        env={
            **os.environ,
            "NO_PROXY": "127.0.0.1",
            "TEMP": str(tmp_path),
            "TMP": str(tmp_path),
        },
        capture_output=True,
        encoding="utf-8",
        timeout=30,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert "源文件内容已进入请求；修改后用例指纹变化，基线告警通过。" in result.stdout
