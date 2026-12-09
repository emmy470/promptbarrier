import json
import os
import subprocess
import sys
from pathlib import Path
from shutil import copytree

import pytest

EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "support-summary"


@pytest.mark.parametrize("leak_email", [False, True], ids=["passing", "privacy-regression"])
def test_support_summary_mock_runs_cli_gate(tmp_path: Path, leak_email: bool) -> None:
    example = copytree(EXAMPLE, tmp_path / "support-summary")
    config = (example / "gate.yaml").read_bytes()
    if leak_email:
        replies_path = example / "mock-replies.json"
        replies = json.loads(replies_path.read_text(encoding="utf-8"))
        replies["invoice-resend"]["summary"] += "客户邮箱为 invoice@example.invalid。"
        replies_path.write_text(json.dumps(replies, ensure_ascii=False), encoding="utf-8")

    result = subprocess.run(
        [sys.executable, "-I", "-X", "utf8", str(example / "run_mock.py"), "--format", "json"],
        cwd=tmp_path,
        env={**os.environ, "PROMPTBARRIER_SUPPORT_API_KEY": ""},
        capture_output=True,
        encoding="utf-8",
        timeout=30,
        check=False,
    )

    assert result.returncode == int(leak_email), result.stderr
    report = json.loads(result.stdout)
    assert report["summary"] == {"pass": 4 - int(leak_email), "fail": int(leak_email), "error": 0}
    gate = report["gate"]
    assert gate["exit_code"] == result.returncode
    assert gate["endpoints"]["support-summary-mock"]["total_cost_usd"] == 0
    assert [(issue["rule"], issue["case_id"]) for issue in gate["issues"]] == (
        [("fail_on_critical_tag", "invoice-resend")] if leak_email else []
    )
    assert "invoice@example.invalid" not in result.stdout
    assert (example / "gate.yaml").read_bytes() == config
    assert not (example / "gate.baseline.json").exists()
