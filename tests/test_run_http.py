import json
import os
import subprocess
import sys
from collections import Counter
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from socket import socket
from threading import Event, Thread

import yaml


@contextmanager
def chat_server(
    responses: Mapping[tuple[str, str], dict[str, object] | None],
) -> Iterator[tuple[str, list[tuple[str, str]]]]:
    calls: list[tuple[str, str]] = []
    finished = Event()

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            key = (self.path, request["messages"][0]["content"])
            calls.append(key)
            if key not in responses:
                self.send_error(404)
                return
            payload = responses[key]
            if payload is None:
                finished.wait()
                return
            body = json.dumps(payload).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}", calls
        finally:
            finished.set()
            server.shutdown()
            thread.join()


def endpoint(name: str, base_url: str, **prices: float) -> dict[str, object]:
    return {
        "name": name,
        "provider": "openai-compatible",
        "base_url": base_url,
        "model": "synthetic-model",
        **prices,
    }


def case(case_id: str, *tags: str) -> dict[str, object]:
    return {
        "id": case_id,
        "tags": list(tags),
        "input": {"messages": [{"role": "user", "content": case_id}]},
        "assert": {"type": "exact", "value": "OK"},
    }


def completion(
    text: str = "OK", *, input_tokens: int = 10, output_tokens: int | None = 5
) -> dict[str, object]:
    usage = {"prompt_tokens": input_tokens}
    if output_tokens is not None:
        usage["completion_tokens"] = output_tokens
    return {"choices": [{"message": {"content": text}}], "usage": usage}


def write_gate(directory: Path, **settings: object) -> Path:
    config = directory / "gate.yaml"
    config.write_text(yaml.safe_dump({"version": 1, **settings}), encoding="utf-8")
    return config


def cli(config: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-I", "-X", "utf8", "-m", "promptbarrier", *args, "--config", str(config)],
        cwd=config.parent,
        env={**os.environ, "NO_PROXY": "127.0.0.1"},
        capture_output=True,
        encoding="utf-8",
        timeout=30,
        check=False,
    )


def test_run_reports_execution_error_when_all_endpoints_refuse_connections(tmp_path: Path) -> None:
    with socket() as candidate, socket() as backup:
        # Keep both ports reserved without listening so no other server can accept the requests.
        candidate.bind(("127.0.0.1", 0))
        backup.bind(("127.0.0.1", 0))
        config = write_gate(
            tmp_path,
            endpoints=[
                endpoint("candidate", f"http://127.0.0.1:{candidate.getsockname()[1]}"),
                endpoint("backup", f"http://127.0.0.1:{backup.getsockname()[1]}"),
            ],
            cases=[case("probe")],
        )
        result = cli(config, "run", "--format", "json")

    assert result.returncode == 3, result.stderr
    report = json.loads(result.stdout)
    assert report["summary"] == {"pass": 0, "fail": 0, "error": 2}
    assert report["gate"]["exit_code"] == 3
    assert [
        (item["endpoint"], item["case_id"], item["error_kind"], item["attempts"])
        for item in report["results"]
    ] == [("candidate", "probe", "transport", 3), ("backup", "probe", "transport", 3)]
    assert all(item["assertion_status"] is None for item in report["results"])


def test_run_keeps_successes_and_assertion_failures_when_an_endpoint_times_out(
    tmp_path: Path,
) -> None:
    responses = {
        ("/healthy/chat/completions", "primary"): completion(),
        ("/healthy/chat/completions", "secondary"): completion("REGRESSED"),
        ("/unstable/chat/completions", "primary"): completion(),
        ("/unstable/chat/completions", "secondary"): None,
    }
    with chat_server(responses) as (base_url, calls):
        config = write_gate(
            tmp_path,
            defaults={"timeout_s": 1},
            endpoints=[endpoint(name, f"{base_url}/{name}") for name in ("healthy", "unstable")],
            cases=[case("primary"), case("secondary")],
        )
        result = cli(config, "run", "--format", "json")

    assert result.returncode == 3, result.stderr
    report = json.loads(result.stdout)
    assert report["summary"] == {"pass": 2, "fail": 1, "error": 1}
    assert report["gate"] == {"exit_code": 3, "endpoints": {}, "comparison": None, "issues": []}
    assert [
        (item["endpoint"], item["case_id"], item["status"], item["error_kind"], item["attempts"])
        for item in report["results"]
    ] == [
        ("healthy", "primary", "pass", None, 1),
        ("healthy", "secondary", "fail", None, 1),
        ("unstable", "primary", "pass", None, 1),
        ("unstable", "secondary", "error", "timeout", 3),
    ]
    expected_calls = Counter({key: 1 for key in responses})
    expected_calls["/unstable/chat/completions", "secondary"] = 3
    assert Counter(calls) == expected_calls


def test_run_keeps_unknown_costs_distinct_from_known_costs(tmp_path: Path) -> None:
    responses = {
        ("/priced/chat/completions", "primary"): completion(),
        ("/priced/chat/completions", "secondary"): completion(input_tokens=5, output_tokens=0),
        ("/unmetered/chat/completions", "primary"): completion(output_tokens=None),
        ("/unmetered/chat/completions", "secondary"): completion(),
        ("/unpriced/chat/completions", "primary"): completion(),
        ("/unpriced/chat/completions", "secondary"): completion(),
    }
    with chat_server(responses) as (base_url, _):
        prices = {"price_per_1k_input": 1.0, "price_per_1k_output": 2.0}
        config = write_gate(
            tmp_path,
            endpoints=[
                endpoint("priced", f"{base_url}/priced", **prices),
                endpoint("unmetered", f"{base_url}/unmetered", **prices),
                endpoint("unpriced", f"{base_url}/unpriced", price_per_1k_input=1.0),
            ],
            cases=[case("primary"), case("secondary")],
            thresholds={"max_case_cost_usd": 0.02},
        )
        result = cli(config, "run", "--format", "json")

    assert result.returncode == 0, result.stderr
    report = json.loads(result.stdout)
    assert report["summary"] == {"pass": 6, "fail": 0, "error": 0}
    assert {
        name: metrics["total_cost_usd"] for name, metrics in report["gate"]["endpoints"].items()
    } == {"priced": 0.025, "unmetered": None, "unpriced": None}
    assert [
        (issue["endpoint"], issue["case_id"], issue["level"], issue["rule"])
        for issue in report["gate"]["issues"]
    ] == [
        ("unmetered", "primary", "warn", "max_case_cost_usd"),
        ("unpriced", "primary", "warn", "max_case_cost_usd"),
        ("unpriced", "secondary", "warn", "max_case_cost_usd"),
    ]


def test_run_filters_requests_and_checks_absolute_cost_limit_by_tag(tmp_path: Path) -> None:
    route = "/v1/chat/completions"
    responses = {
        (route, "priority"): completion(input_tokens=5, output_tokens=0),
        (route, "full"): completion(input_tokens=5, output_tokens=0),
    }
    with chat_server(responses) as (base_url, calls):
        config = write_gate(
            tmp_path,
            endpoints=[
                endpoint(
                    "candidate", f"{base_url}/v1", price_per_1k_input=1.0, price_per_1k_output=2.0
                )
            ],
            cases=[case("priority", "core", "smoke"), case("full", "core")],
            thresholds={"max_case_cost_usd": 0.015, "max_total_cost_increase_pct": 20},
        )
        baseline = cli(config, "baseline", "update")
        assert baseline.returncode == 0, baseline.stderr
        responses[route, "priority"] = completion()

        full = cli(config, "run", "--format", "json")
        assert full.returncode == 1, full.stderr
        full_gate = json.loads(full.stdout)["gate"]
        assert full_gate["comparison"]["endpoints"]["candidate"]["total_cost_increase_pct"] == 150
        assert {issue["rule"] for issue in full_gate["issues"]} == {
            "max_case_cost_usd",
            "max_total_cost_increase_pct",
        }

        before_filter = len(calls)
        filtered = cli(config, "run", "--tag", "smoke", "--format", "json")

    assert filtered.returncode == 1, filtered.stderr
    assert calls[before_filter:] == [(route, "priority")]
    report = json.loads(filtered.stdout)
    assert report["summary"] == {"pass": 1, "fail": 0, "error": 0}
    (item,) = report["results"]
    assert item["case_id"] == "priority"
    assert item["tokens"] == {"input": 10, "output": 5}
    gate = report["gate"]
    comparison = gate["comparison"]
    assert comparison["cases_digest_changed"] is False
    difference = comparison["endpoints"]["candidate"]
    assert difference["baseline"] is None
    assert difference["total_cost_increase_pct"] is None
    assert set(difference["cases"]) == {"priority"}
    assert difference["cases"]["priority"]["cost_delta_usd"] == 0.015
    assert gate["endpoints"]["candidate"]["total_cost_usd"] == 0.02
    assert [(issue["rule"], issue["level"], issue["case_id"]) for issue in gate["issues"]] == [
        ("cost_growth_skipped_scope", "warn", None),
        ("max_case_cost_usd", "fail", "priority"),
    ]
