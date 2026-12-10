"""Generate, complete, and check a gate for two existing prompt files."""

import argparse
import json
import os
import shutil
import subprocess
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread

import yaml

PROMPTS = Path(__file__).resolve().parent / "prompts"
CASES = {
    "invoice.txt": ({"invoice_id": "INV-DEMO-201"}, "已登记发票 INV-DEMO-201 的补发请求。"),
    "support/refund.md": (
        {"order_id": "ORDER-DEMO-101", "window_days": "7"},
        "ORDER-DEMO-101 支持 7 天内申请退款。",
    ),
}


def run(command: list[str], workdir: Path, env: dict[str, str]) -> str:
    result = subprocess.run(
        command,
        cwd=workdir,
        env=env,
        capture_output=True,
        encoding="utf-8",
        check=False,
        timeout=35,
    )
    if result.returncode:
        raise RuntimeError(f"{command} 返回 {result.returncode}\n{result.stdout}{result.stderr}")
    return result.stdout


def complete_gate(path: Path, port: int) -> dict[str, str]:
    gate = yaml.safe_load(path.read_text(encoding="utf-8"))
    if [case["id"] for case in gate["cases"]] != list(CASES):
        raise RuntimeError("生成的用例缺少已有提示词")
    gate["endpoints"][0].update(model="synthetic-demo", base_url=f"http://127.0.0.1:{port}/v1")
    replies = {}
    for case in gate["cases"]:
        values, reply = CASES[case["id"]]
        if case["description"] != f"待填写变量 {'、'.join(values)}":
            raise RuntimeError(f"{case['id']} 的变量提取结果不符")
        message = case["input"]["messages"][0]
        for variable, value in values.items():
            message["content"] = message["content"].replace(f"{{{{ {variable} }}}}", value)
        case["assert"].update(type="exact", value=reply)
        replies[message["content"]] = reply
    path.write_text(yaml.safe_dump(gate, allow_unicode=True, sort_keys=False), encoding="utf-8")
    return replies


def check_action(workdir: Path, env: dict[str, str]) -> None:
    outputs = workdir / "action-outputs.txt"
    summary = workdir / "action-summary.md"
    run(
        [sys.executable, "-X", "utf8", "-I", "-m", "promptbarrier.integrations.github_action"],
        workdir,
        {
            **env,
            "PROMPTBARRIER_CONFIG": "gate.yaml",
            "PROMPTBARRIER_ENDPOINTS": "",
            "PROMPTBARRIER_REQUIRE_BASELINE": "true",
            "RUNNER_TEMP": str(workdir),
            "GITHUB_OUTPUT": str(outputs),
            "GITHUB_STEP_SUMMARY": str(summary),
        },
    )
    report = summary.read_text(encoding="utf-8")
    if "exit-code=0" not in outputs.read_text(encoding="utf-8").splitlines() or (
        "通过 2 · 失败 0 · 错误 0" not in report or "门禁退出码 `0`" not in report
    ):
        raise RuntimeError(f"首次 CI 检查未通过\n{report}")
    print("首次 CI 检查通过，Action 退出码 0。")


def run_mock(command: list[str], *, check_first_ci: bool) -> None:
    replies: dict[str, str]

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            if self.path != "/v1/chat/completions":
                self.send_error(404)
                return
            try:
                request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                text = request["messages"][-1]["content"]
                reply = replies[text]
            except (KeyError, IndexError, TypeError, ValueError):
                self.send_error(400)
                return
            body = json.dumps({"choices": [{"message": {"content": reply}}]}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args: object) -> None:
            pass

    env = {**os.environ, "NO_PROXY": "127.0.0.1", "NO_COLOR": "1"}
    with (
        TemporaryDirectory(prefix="promptbarrier-init-") as directory,
        ThreadingHTTPServer(("127.0.0.1", 0), Handler) as endpoint,
    ):
        workdir = Path(directory)
        shutil.copytree(PROMPTS, workdir / "prompts")
        run([*command, "init"], workdir, env)
        replies = complete_gate(workdir / "gate.yaml", endpoint.server_port)
        server = Thread(target=endpoint.serve_forever, daemon=True)
        server.start()
        try:
            run([*command, "baseline", "update", "--reason", "建立首次 CI 基线"], workdir, env)
            report = json.loads(run([*command, "run", "--format", "json"], workdir, env))
            if (
                report["summary"] != {"pass": 2, "fail": 0, "error": 0}
                or report["gate"]["exit_code"] != 0
            ):
                raise RuntimeError(f"生成的用例执行失败\n{report}")
            print("已生成 2 条用例，基线已写入，CLI 通过 2/2 项，退出码 0。")
            if check_first_ci:
                check_action(workdir, env)
        finally:
            endpoint.shutdown()
            server.join()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--executable", type=Path, help="验证指定的独立程序")
    binary = parser.parse_args().executable
    command = (
        [str(binary.resolve())] if binary else [sys.executable, "-X", "utf8", "-m", "promptbarrier"]
    )
    run_mock(command, check_first_ci=binary is None)


if __name__ == "__main__":
    main()
