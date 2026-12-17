import json
import os
import subprocess
import sys
import time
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


def test_support_summary_mock_config_omits_optional_sampling_defaults(tmp_path: Path) -> None:
    serve_dir = tmp_path / "serve"
    process = subprocess.Popen(
        [
            sys.executable,
            "-I",
            "-X",
            "utf8",
            str(EXAMPLE / "run_mock.py"),
            "--serve-dir",
            str(serve_dir),
        ],
        cwd=tmp_path,
        env={**os.environ, "PROMPTBARRIER_SUPPORT_API_KEY": ""},
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    gate_path = serve_dir / "gate.yaml"
    try:
        deadline = time.monotonic() + 10
        while not gate_path.exists() and time.monotonic() < deadline:
            assert process.poll() is None, "mock server exited before writing gate.yaml"
            time.sleep(0.05)
        assert gate_path.exists()
        gate = json.loads(gate_path.read_text(encoding="utf-8"))
        assert "samples" not in gate["defaults"]
        assert "min_sample_pass_rate" not in gate["thresholds"]
    finally:
        process.terminate()
        process.wait(timeout=10)
