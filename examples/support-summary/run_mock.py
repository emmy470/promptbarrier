"""Run the support-summary gate against fixed responses on loopback."""

import argparse
import json
import os
import subprocess
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread

from promptbarrier.config import load_config
from promptbarrier.models import Endpoint
from promptbarrier.report import OutputFormat

EXAMPLE = Path(__file__).resolve().parent


def run_mock(output_format: str) -> int:
    try:
        config = load_config(EXAMPLE / "gate.yaml")
        fixtures = json.loads((EXAMPLE / "mock-replies.json").read_text(encoding="utf-8"))
        replies = {case.input.messages[-1].content: fixtures[case.id] for case in config.cases}
    except (KeyError, OSError, TypeError, ValueError) as exc:
        print(f"无法加载客服摘要示例：{exc}", file=sys.stderr)
        return 2

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            if self.path != "/v1/chat/completions":
                self.send_error(404)
                return
            try:
                request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                reply = replies[request["messages"][-1]["content"]]
            except (IndexError, KeyError, TypeError, ValueError):
                self.send_error(400)
                return

            body = json.dumps(
                {
                    "choices": [{"message": {"content": json.dumps(reply, ensure_ascii=False)}}],
                    "usage": {"prompt_tokens": 120, "completion_tokens": 45},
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
        TemporaryDirectory(prefix="promptbarrier-support-") as workdir,
    ):
        endpoint = Endpoint.model_validate(
            {
                "name": "support-summary-mock",
                "provider": "openai-compatible",
                "base_url": f"http://127.0.0.1:{server.server_port}/v1",
                "model": "support-summary-mock",
                "price_per_1k_input": 0.0,
                "price_per_1k_output": 0.0,
            }
        )
        mock_config = config.model_copy(update={"endpoints": [endpoint], "baseline": None})
        path = Path(workdir) / "gate.yaml"
        path.write_text(mock_config.model_dump_json(by_alias=True), encoding="utf-8")

        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            return subprocess.run(
                [
                    sys.executable,
                    "-X",
                    "utf8",
                    "-m",
                    "promptbarrier",
                    "run",
                    "--config",
                    str(path),
                    "--format",
                    output_format,
                ],
                env={**os.environ, "NO_PROXY": "127.0.0.1"},
                check=False,
            ).returncode
        finally:
            server.shutdown()
            thread.join()


def main() -> int:
    parser = argparse.ArgumentParser(description="使用本机 mock 端点评测合成客服工单。")
    parser.add_argument("--format", choices=list(OutputFormat), default=OutputFormat.TEXT)
    return run_mock(parser.parse_args().format)


if __name__ == "__main__":
    raise SystemExit(main())
