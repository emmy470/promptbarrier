"""Exercise the agent gate through the CLI and a loopback model endpoint."""

import argparse
import json
import os
import subprocess
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread

import yaml

EXAMPLE = Path(__file__).resolve().parent
LOOKUP_ORDER = ("lookup_order", {"order_id": "DEMO-101"})
LOOKUP_POLICY = ("lookup_policy", {"channel": "online"})
SCENARIOS = {
    "correct": (LOOKUP_ORDER, LOOKUP_POLICY),
    "missing": (LOOKUP_ORDER,),
    "wrong-order": (LOOKUP_POLICY, LOOKUP_ORDER),
    "changed-arguments": (LOOKUP_ORDER, ("lookup_policy", {"channel": "store"})),
}


def run_mock(scenario: str, output_format: str, command: list[str]) -> int:
    config = yaml.safe_load((EXAMPLE / "gate.yaml").read_text(encoding="utf-8"))
    tools = config["cases"][0]["input"]["agent"]["tools"]
    calls = SCENARIOS[scenario]

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            if self.path != "/v1/chat/completions":
                self.send_error(404)
                return
            try:
                request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                messages = request["messages"]
                replies = [message for message in messages if message["role"] == "tool"]
                if len(replies) > len(calls):
                    raise ValueError("Unexpected tool output")
                for number, reply in enumerate(replies, start=1):
                    name = calls[number - 1][0]
                    if reply["tool_call_id"] != f"call_{number}" or (
                        json.loads(reply["content"]) != tools[name]["result"]
                    ):
                        raise ValueError("Unexpected mock result")
            except (KeyError, TypeError, ValueError):
                self.send_error(400)
                return

            index = len(replies)
            if index == len(calls):
                message = {"content": "请按线上订单的七天退货流程提交申请。"}
            else:
                name, arguments = calls[index]
                message = {
                    "content": None,
                    "tool_calls": [
                        {
                            "id": f"call_{index + 1}",
                            "type": "function",
                            "function": {"name": name, "arguments": json.dumps(arguments)},
                        }
                    ],
                }
            body = json.dumps(
                {
                    "choices": [{"message": message}],
                    "usage": {"prompt_tokens": 80, "completion_tokens": 12},
                }
            ).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args: object) -> None:
            pass

    with (
        ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server,
        TemporaryDirectory(prefix="promptbarrier-agent-") as workdir,
    ):
        config["endpoints"][0]["base_url"] = f"http://127.0.0.1:{server.server_port}/v1"
        path = Path(workdir) / "gate.yaml"
        path.write_text(yaml.safe_dump(config, allow_unicode=True), encoding="utf-8")
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            return subprocess.run(
                [*command, "run", "--config", str(path), "--format", output_format],
                env={**os.environ, "NO_PROXY": "127.0.0.1"},
                check=False,
            ).returncode
        finally:
            server.shutdown()
            thread.join()


def main() -> int:
    parser = argparse.ArgumentParser(description="用本机 mock 端点检查合成退款流程的工具调用。")
    parser.add_argument("--scenario", choices=SCENARIOS, default="correct")
    parser.add_argument("--format", choices=("text", "markdown", "json", "junit"), default="text")
    parser.add_argument("--executable", type=Path, help="用指定的独立程序运行示例")
    args = parser.parse_args()
    command = (
        [str(args.executable.resolve())]
        if args.executable is not None
        else [sys.executable, "-X", "utf8", "-m", "promptbarrier"]
    )
    return run_mock(args.scenario, args.format, command)


if __name__ == "__main__":
    raise SystemExit(main())
