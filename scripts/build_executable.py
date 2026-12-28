"""Build and smoke-test the standalone executable for this runner."""

import argparse
import json
import os
import platform
import shutil
import subprocess
import sys
import sysconfig
import tempfile
import tomllib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.metadata import distributions
from pathlib import Path
from threading import Lock, Thread
from xml.etree.ElementTree import fromstring

import yaml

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
    with tempfile.TemporaryDirectory(prefix="build-", dir=output_dir) as directory:
        build = Path(directory)
        payload = build / "payload"
        subprocess.run(
            [
                sys.executable,
                "-m",
                "PyInstaller",
                "--name=promptbarrier",
                "--onefile",
                "--copy-metadata=promptbarrier",
                "--collect-data=promptbarrier",
                "--collect-data=jsonschema_specifications",
                "--python-option=X utf8",
                "--distpath",
                str(payload),
                "--workpath",
                str(build / "work"),
                "--specpath",
                str(build),
                str(ROOT / "src/promptbarrier/__main__.py"),
            ],
            cwd=ROOT,
            env={**os.environ, "PYINSTALLER_CONFIG_DIR": str(build / "cache")},
            check=True,
        )
        binary = payload / ("promptbarrier.exe" if system == "windows" else "promptbarrier")
        scratch = build / "smoke"
        scratch.mkdir()
        smoke_test(binary, version, scratch)
        smoke_test_agent(binary)
        subprocess.run(
            [
                sys.executable,
                "-X",
                "utf8",
                str(ROOT / "examples/init-from-prompts/run_mock.py"),
                "--executable",
                str(binary),
            ],
            cwd=ROOT,
            check=True,
            timeout=60,
        )
        subprocess.run(
            [
                sys.executable,
                "-X",
                "utf8",
                str(ROOT / "examples/file-references/run_mock.py"),
                "--executable",
                str(binary),
            ],
            cwd=ROOT,
            check=True,
            timeout=60,
        )
        shutil.copyfile(ROOT / "LICENSE", payload / "LICENSE")
        copy_dependency_licenses(payload / "licenses")
        asset = shutil.make_archive(
            str(output_dir / f"promptbarrier-{version}-{target}"),
            "zip" if system == "windows" else "gztar",
            root_dir=payload,
        )
        print(f"Built and verified {asset}", flush=True)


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


def smoke_test(binary: Path, version: str, scratch: Path) -> None:
    blocking = False
    sampling_calls = {"count": 0}
    sampling_lock = Lock()

    class ModelEndpoint(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            if self.path != "/v1/chat/completions":
                self.send_error(404)
                return
            request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            if any(
                "sampling-flaky" in (message.get("content") or "")
                for message in request["messages"]
            ):
                with sampling_lock:
                    sampling_calls["count"] += 1
                    call = sampling_calls["count"]
                reply = "NO" if call % 3 == 2 else "OK"
            elif any(
                "multi-assertion" in (message.get("content") or "")
                for message in request["messages"]
            ):
                reply = '{"order_id":"DEMO-MULTI","note":"safe"}'
            elif request["messages"][0]["role"] == "system":
                reply = "synthetic failure" if blocking else '{"order_id":"DEMO","total":199.5}'
            else:
                reply = "7 天"
            body = json.dumps({"choices": [{"message": {"content": reply}}]}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args: object) -> None:
            pass

    env = {
        **os.environ,
        "NO_PROXY": "127.0.0.1,localhost",
        "no_proxy": "127.0.0.1,localhost",
        "NO_COLOR": "1",
    }

    def run(*args: str, code: int = 0) -> str:
        executed = subprocess.run(
            [binary, *args],
            cwd=scratch,
            env=env,
            encoding="utf-8",
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            check=False,
            timeout=45,
        )
        if executed.returncode != code:
            raise RuntimeError(
                f"{args} returned {executed.returncode}, expected {code}\n{executed.stdout}"
            )
        return executed.stdout

    if run("--version").strip() != f"promptbarrier {version}":
        raise RuntimeError("Executable version does not match pyproject.toml")
    help_text = run("--help")
    for command in ("baseline", "demo", "validate", "report"):
        if command not in help_text:
            raise RuntimeError(f"Executable help is missing the {command} command")

    demo_report = json.loads(run("demo", "--format", "json"))
    if demo_report.get("synthetic") is not True or demo_report.get("summary") != {
        "exit_codes": [0, 1, 0],
        "expected_exit_codes": [0, 1, 0],
        "verified": True,
    }:
        raise RuntimeError("Standalone built-in demo did not return 0 → 1 → 0")
    if "invoice@example.invalid" in json.dumps(demo_report):
        raise RuntimeError("Standalone built-in demo disclosed the synthetic email")
    demo_text = run("demo")
    if "门禁退出码 0 → 1 → 0" not in demo_text or "fail_on_critical_tag" not in demo_text:
        raise RuntimeError("Standalone built-in demo text report is incomplete")

    validation = run("validate", "--config", str(ROOT / "examples/gate.yaml"))
    if "配置有效" not in validation or "基线" not in validation:
        raise RuntimeError("Standalone validation did not accept the example config")
    validation_json = json.loads(
        run("validate", "--config", str(ROOT / "examples/gate.yaml"), "--format", "json")
    )
    if validation_json.get("loaded") is not True or validation_json.get("valid") is not True:
        raise RuntimeError("Standalone JSON validation did not accept the example config")
    invalid_path = scratch / "invalid-validation.yaml"
    invalid_path.write_text("version: [\n", encoding="utf-8")
    run("validate", "--config", str(invalid_path), code=2)
    missing_baseline = scratch / "validation-missing-baseline.yaml"
    document = yaml.safe_load((ROOT / "examples/gate.yaml").read_text(encoding="utf-8"))
    document["baseline"] = "absent-validation-baseline.json"
    missing_baseline.write_text(
        yaml.safe_dump(document, allow_unicode=True, sort_keys=False), encoding="utf-8"
    )
    run("validate", "--config", str(missing_baseline), code=0)
    missing_required = run(
        "validate",
        "--config",
        str(missing_baseline),
        "--require-baseline",
        code=2,
    )
    if "baseline_missing" not in missing_required:
        raise RuntimeError("Standalone validation omitted the required-baseline diagnostic")
    missing_key = scratch / "validation-missing-key.yaml"
    key_document = yaml.safe_load((ROOT / "examples/gate.yaml").read_text(encoding="utf-8"))
    key_variable = "PROMPTBARRIER_RELEASE_VALIDATE_MISSING_KEY"
    key_document["endpoints"][0]["api_key_env"] = key_variable
    missing_key.write_text(
        yaml.safe_dump(key_document, allow_unicode=True, sort_keys=False), encoding="utf-8"
    )
    env.pop(key_variable, None)
    missing_key_output = run(
        "validate",
        "--config",
        str(missing_key),
        "--format",
        "json",
        code=2,
    )
    missing_key_report = json.loads(missing_key_output)
    if missing_key_report["environment"][0]["status"] != "missing":
        raise RuntimeError("Standalone validation did not report missing key state")
    if key_variable not in missing_key_output or "demo-token" in missing_key_output:
        raise RuntimeError("Standalone validation disclosed or omitted credential metadata")

    with ThreadingHTTPServer(("127.0.0.1", 0), ModelEndpoint) as endpoint:
        config = yaml.safe_load((ROOT / "examples/gate.yaml").read_text(encoding="utf-8"))
        config["endpoints"][0]["base_url"] = f"http://127.0.0.1:{endpoint.server_port}/v1"
        (scratch / "gate.yaml").write_text(
            yaml.safe_dump(config, allow_unicode=True), encoding="utf-8"
        )
        server = Thread(target=endpoint.serve_forever, daemon=True)
        server.start()
        try:
            run("baseline", "update", "--reason", "独立程序发版验收")
            report = json.loads(run("run", "--format", "json"))
            if report["summary"] != {"pass": 2, "fail": 0, "error": 0}:
                raise RuntimeError("Standalone run did not pass both example cases")
            blocking = True
            report_text = run("run", "--format", "markdown", "--save-last", code=1)
            if "通过 1 · 失败 1 · 错误 0" not in report_text or "门禁退出码 `1`" not in report_text:
                raise RuntimeError("Unexpected Markdown gate report")
            if run("report", "--last", "--format", "md") != report_text:
                raise RuntimeError("Offline Markdown differs from the blocked run")
            run("report", "--last", "--format", "html", "--output", "blocked.html")
            blocked = (scratch / "blocked.html").read_text(encoding="utf-8")
            if "门禁退出码 1" not in blocked or "data:image/png;base64," not in blocked:
                raise RuntimeError("Standalone HTML report is incomplete")

            endpoint_config = config["endpoints"][0]
            sampling_config = {
                "version": 1,
                "defaults": {"concurrency": 1, "samples": 3},
                "endpoints": [endpoint_config],
                "cases": [
                    {
                        "id": "sampling-flaky",
                        "input": {"messages": [{"role": "user", "content": "sampling-flaky"}]},
                        "assert": {"type": "exact", "value": "OK"},
                    }
                ],
                "thresholds": {
                    "min_pass_rate": 0,
                    "min_sample_pass_rate": 0.67,
                    "fail_on_critical_tag": True,
                },
                "baseline": "sampling.baseline.json",
            }
            sampling_path = scratch / "sampling.yaml"
            sampling_path.write_text(
                yaml.safe_dump(sampling_config, allow_unicode=True), encoding="utf-8"
            )
            sampling_calls["count"] = 0
            run(
                "baseline",
                "update",
                "--config",
                str(sampling_path),
                "--reason",
                "重复采样发版验收",
            )
            baseline = json.loads((scratch / "sampling.baseline.json").read_text(encoding="utf-8"))
            baseline_case = baseline["endpoints"][endpoint_config["name"]]["cases"][
                "sampling-flaky"
            ]
            if (
                baseline_case["status"],
                baseline_case["sample_count"],
                baseline_case["passed_samples"],
            ) != ("flaky", 3, 2):
                raise RuntimeError("Standalone baseline did not record sampling metadata")

            sampling_calls["count"] = 0
            report = json.loads(run("run", "--config", str(sampling_path), "--format", "json"))
            result = report["results"][0]
            if (
                report["summary"] != {"pass": 0, "flaky": 1, "fail": 0, "error": 0}
                or result["status"] != "flaky"
                or (result["sample_count"], result["passed_samples"]) != (3, 2)
            ):
                raise RuntimeError("Standalone executable did not accept ordinary flaky sampling")

            sampling_config["cases"][0]["tags"] = ["critical"]
            sampling_path.write_text(
                yaml.safe_dump(sampling_config, allow_unicode=True), encoding="utf-8"
            )
            sampling_calls["count"] = 0
            blocked = json.loads(
                run("run", "--config", str(sampling_path), "--format", "json", code=1)
            )
            if "fail_on_critical_tag" not in {issue["rule"] for issue in blocked["gate"]["issues"]}:
                raise RuntimeError("Standalone executable did not block critical flaky sampling")

            multi_config = {
                "version": 1,
                "endpoints": [endpoint_config],
                "cases": [
                    {
                        "id": "multi-pass",
                        "input": {
                            "messages": [{"role": "user", "content": "multi-assertion-pass"}]
                        },
                        "assert": [
                            {
                                "type": "json_schema",
                                "json_schema": {
                                    "type": "object",
                                    "required": ["order_id", "note"],
                                    "properties": {
                                        "order_id": {"type": "string"},
                                        "note": {"type": "string"},
                                    },
                                },
                            },
                            {"type": "contains", "value": "DEMO-MULTI"},
                            {"type": "not_regex", "value": "(?i)secret"},
                        ],
                    },
                    {
                        "id": "multi-fail",
                        "input": {
                            "messages": [{"role": "user", "content": "multi-assertion-fail"}]
                        },
                        "assert": [
                            {"type": "not_regex", "value": "DEMO-MULTI"},
                            {"type": "contains", "value": "DEMO-MULTI"},
                        ],
                    },
                ],
            }
            multi_path = scratch / "multi-assertions.yaml"
            multi_path.write_text(
                yaml.safe_dump(multi_config, allow_unicode=True), encoding="utf-8"
            )
            multi_report = json.loads(
                run(
                    "run",
                    "--config",
                    str(multi_path),
                    "--format",
                    "json",
                    code=1,
                )
            )
            first, second = multi_report["results"]
            if [item["status"] for item in first["assertions"]] != ["pass", "pass", "pass"]:
                raise RuntimeError("Standalone executable did not report passing assertions")
            if [item["status"] for item in second["assertions"]] != ["fail", "pass"]:
                raise RuntimeError("Standalone executable did not report failing assertions")
            multi_text = run("run", "--config", str(multi_path), code=1)
            if "断言 1（not_regex） FAIL" not in multi_text or "门禁退出码 1" not in multi_text:
                raise RuntimeError("Standalone text report omitted multi-assertion details")
            multi_markdown = run(
                "run",
                "--config",
                str(multi_path),
                "--format",
                "markdown",
                code=1,
            )
            if "### 逐断言结果" not in multi_markdown or "门禁退出码 `1`" not in multi_markdown:
                raise RuntimeError("Standalone Markdown report omitted multi-assertion details")
            multi_html = run("run", "--config", str(multi_path), "--format", "html", code=1)
            if "断言 1 · not_regex" not in multi_html or "门禁退出码 1" not in multi_html:
                raise RuntimeError("Standalone HTML report omitted multi-assertion details")
            multi_junit = fromstring(
                run(
                    "run",
                    "--config",
                    str(multi_path),
                    "--format",
                    "junit",
                    code=1,
                )
            )
            total = multi_junit.find("properties/property[@name='promptbarrier.assertions.total']")
            failed = multi_junit.find(
                "properties/property[@name='promptbarrier.assertions.failed']"
            )
            if (
                total is None
                or total.get("value") != "5"
                or failed is None
                or failed.get("value") != "1"
            ):
                raise RuntimeError("Standalone JUnit report omitted multi-assertion counts")
        finally:
            endpoint.shutdown()
            server.join()


def smoke_test_agent(binary: Path) -> None:
    scenarios = {
        "correct": (0, None),
        "missing": (1, "缺少第 2 次工具调用 'lookup_policy'"),
        "wrong-order": (1, "第 1 次工具调用 期望 'lookup_order'，实际 'lookup_policy'"),
        "changed-arguments": (1, "第 2 次工具调用 'lookup_policy' 的参数与预期不同"),
    }
    for scenario, (exit_code, reason) in scenarios.items():
        finished = subprocess.run(
            [
                sys.executable,
                "-X",
                "utf8",
                str(ROOT / "examples/agent-tools/run_mock.py"),
                "--executable",
                str(binary),
                "--scenario",
                scenario,
                "--format",
                "junit",
            ],
            cwd=ROOT,
            capture_output=True,
            encoding="utf-8",
            check=False,
            timeout=60,
        )
        if finished.returncode != exit_code:
            raise RuntimeError(
                f"Agent smoke test {scenario} returned {finished.returncode}, expected {exit_code}"
                f"\n{finished.stdout}\n{finished.stderr}"
            )
        report = fromstring(finished.stdout)
        case = report.find("testcase[@name='check-refund-policy']")
        if case is None or case.findtext("failure") != reason:
            raise RuntimeError(f"Unexpected JUnit failure for {scenario}\n{finished.stdout}")
        print(f"Agent smoke test {scenario}: exit {exit_code} and JUnit verified", flush=True)


if __name__ == "__main__":
    main()
