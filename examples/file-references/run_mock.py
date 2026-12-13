"""Verify that a gate reads a prompt file and warns after its digest changes."""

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

EXAMPLE = Path(__file__).resolve().parent
REPLY = "退款已到账，预计 3 个工作日内完成。"


def run(command: list[str], workdir: Path, env: dict[str, str], code: int = 0) -> str:
    result = subprocess.run(
        command,
        cwd=workdir,
        env=env,
        capture_output=True,
        encoding="utf-8",
        check=False,
        timeout=35,
    )
    if result.returncode != code:
        raise RuntimeError(
            f"{command} 返回 {result.returncode}，预期 {code}\n{result.stdout}{result.stderr}"
        )
    return result.stdout


def run_mock(command: list[str]) -> None:
    replies: dict[str, str] = {}

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            if self.path != "/v1/chat/completions":
                self.send_error(404)
                return
            try:
                request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                messages = request["messages"]
                if any(set(message) != {"role", "content"} for message in messages):
                    raise ValueError("content_file 不应进入模型请求")
                reply = replies[messages[-1]["content"]]
                if "客服摘要助手" not in messages[0]["content"]:
                    raise ValueError("源文件内容未进入系统消息")
            except (IndexError, KeyError, TypeError, ValueError):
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
        TemporaryDirectory(prefix="promptbarrier-files-") as directory,
        ThreadingHTTPServer(("127.0.0.1", 0), Handler) as endpoint,
    ):
        workdir = Path(directory)
        shutil.copytree(EXAMPLE / "prompts", workdir / "prompts")
        gate = yaml.safe_load((EXAMPLE / "gate.yaml").read_text(encoding="utf-8"))
        gate["endpoints"][0]["base_url"] = f"http://127.0.0.1:{endpoint.server_port}/v1"
        (workdir / "gate.yaml").write_text(
            yaml.safe_dump(gate, allow_unicode=True, sort_keys=False), encoding="utf-8"
        )
        replies[gate["cases"][0]["input"]["messages"][-1]["content"]] = REPLY

        server = Thread(target=endpoint.serve_forever, daemon=True)
        server.start()
        try:
            run(
                [*command, "baseline", "update", "--reason", "文件引用示例基线"],
                workdir,
                env,
            )
            first = json.loads(run([*command, "run", "--format", "json"], workdir, env))
            if first["summary"] != {"pass": 1, "fail": 0, "error": 0}:
                raise RuntimeError(f"文件引用示例未通过\n{first}")

            prompt = workdir / "prompts/system.md"
            prompt.write_text(
                prompt.read_text(encoding="utf-8") + "\n复核时保留退款到账时效。\n",
                encoding="utf-8",
            )
            second = json.loads(run([*command, "run", "--format", "json"], workdir, env))
            issues = second["gate"]["issues"]
            if second["gate"]["comparison"]["cases_digest_changed"] is not True or (
                not any(issue["rule"] == "cases_digest_changed" for issue in issues)
            ):
                raise RuntimeError(f"提示词源文件修改后未触发基线指纹告警\n{second}")
            print("源文件内容已进入请求；修改后用例指纹变化，基线告警通过。")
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
    run_mock(command)


if __name__ == "__main__":
    main()
