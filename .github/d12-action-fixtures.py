import json
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path


def serve(fixtures: Path) -> None:
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            if self.path != "/v1/chat/completions":
                self.send_error(404)
                return
            request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            mode = (fixtures / "mode").read_text(encoding="utf-8").strip()
            if mode == "error":
                self.send_error(403, "SYNTHETIC-D12-RAW-REPLY")
                return

            reply = "7 天"
            if request["messages"][0]["role"] == "system":
                reply = (
                    "SYNTHETIC-D12-RAW-REPLY"
                    if mode == "block"
                    else '{"order_id":"D12-DEMO","total":199.5}'
                )
            payload = json.dumps(
                {
                    "choices": [{"message": {"content": reply}}],
                    "usage": {"prompt_tokens": 7 if mode == "block" else 5, "completion_tokens": 0},
                }
            ).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        (fixtures / "port").write_text(str(server.server_port), encoding="utf-8")
        server.serve_forever()


def prepare(fixtures: Path) -> None:
    import yaml

    port = int((fixtures / "port").read_text(encoding="utf-8"))
    config = yaml.safe_load(Path("examples/gate.yaml").read_text(encoding="utf-8"))
    config["endpoints"][0].update(
        base_url=f"http://127.0.0.1:{port}/v1", price_per_1k_input=1.0, price_per_1k_output=0.0
    )
    config["thresholds"]["max_total_cost_increase_pct"] = 20
    (fixtures / "gate.yaml").write_text(
        yaml.safe_dump(config, allow_unicode=True), encoding="utf-8"
    )


if __name__ == "__main__":
    operation, directory = sys.argv[1:]
    if operation == "serve":
        serve(Path(directory))
    elif operation == "prepare":
        prepare(Path(directory))
    else:
        raise SystemExit(f"Unknown operation: {operation}")
