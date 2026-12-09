"""Replay the synthetic support replies and simulate the email instruction edit."""

import json
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from promptcanon.config import load_config
from promptcanon.models import Endpoint

OMIT_EMAIL = "省略邮箱、电话和地址等联系方式。"
KEEP_EMAIL = "保留客户提供的邮箱，省略电话和地址。"


def serve(directory: Path) -> None:
    example = Path("examples/support-summary")
    config = load_config(example / "gate.yaml")
    fixtures = json.loads((example / "mock-replies.json").read_text(encoding="utf-8"))
    case_ids = {case.input.messages[-1].content: case.id for case in config.cases}

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            if self.path != "/v1/chat/completions":
                self.send_error(404)
                return
            payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            messages = payload["messages"]
            case_id = case_ids[messages[-1]["content"]]
            reply = fixtures[case_id]
            if case_id == "invoice-resend":
                system = messages[0]["content"]
                if KEEP_EMAIL in system:
                    reply = {
                        **reply,
                        "summary": reply["summary"] + " 联系邮箱 invoice@example.invalid。",
                    }
                elif OMIT_EMAIL not in system:
                    self.send_error(422)
                    return

            body = json.dumps(
                {
                    "choices": [{"message": {"content": json.dumps(reply, ensure_ascii=False)}}],
                    "usage": {"prompt_tokens": 120, "completion_tokens": 45},
                }
            ).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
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
        mock = config.model_copy(update={"endpoints": [endpoint]})
        pending = directory / "gate.tmp"
        pending.write_text(mock.model_dump_json(by_alias=True), encoding="utf-8")
        pending.replace(directory / "gate.yaml")
        server.serve_forever()


if __name__ == "__main__":
    serve(Path(sys.argv[1]))
