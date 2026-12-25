"""Built-in keyless demo using packaged synthetic support-summary cases."""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass
from enum import StrEnum
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.resources import as_file, files
from threading import Thread
from typing import Any, cast

from httpx import AsyncClient

from promptbarrier.baseline.diff import GateResult, evaluate_gate
from promptbarrier.baseline.store import build_baseline
from promptbarrier.config import ConfigError, load_config
from promptbarrier.models import Endpoint, GateConfig
from promptbarrier.report import OutputFormat, render_results
from promptbarrier.runner.evaluation import CaseResult, evaluate

_DEMO_ENDPOINT = "demo-support-summary"
_EXPECTED_CASE_IDS = frozenset(
    {
        "delivery-missing",
        "refund-pending",
        "invoice-resend",
        "missing-next-action",
    }
)
_EXPECTED_EXIT_CODES = (0, 1, 0)


class DemoError(RuntimeError):
    """The built-in demo could not complete or did not match its expected behavior."""


class DemoFormat(StrEnum):
    TEXT = "text"
    JSON = "json"


@dataclass(frozen=True)
class DemoScenario:
    """One evaluated scenario and its gate verdict."""

    id: str
    title: str
    description: str
    expected_exit_code: int
    settings: GateConfig
    results: tuple[CaseResult, ...]
    gate: GateResult


@dataclass(frozen=True)
class DemoRun:
    """The complete three-scenario demo run."""

    scenarios: tuple[DemoScenario, ...]

    @property
    def exit_codes(self) -> tuple[int, ...]:
        return tuple(scenario.gate.exit_code for scenario in self.scenarios)

    @property
    def blocking_scenario(self) -> DemoScenario:
        for scenario in self.scenarios:
            if scenario.id == "privacy-leak":
                return scenario
        raise DemoError("内置演示缺少阻断场景")


class _DemoServer(ThreadingHTTPServer):
    replies: dict[str, str]


class _DemoHandler(BaseHTTPRequestHandler):
    server: _DemoServer

    def do_POST(self) -> None:
        if self.path != "/v1/chat/completions":
            self.send_error(404)
            return
        try:
            length = int(self.headers.get("Content-Length", ""))
            payload = json.loads(self.rfile.read(length))
            messages = payload["messages"]
            users = [
                message["content"]
                for message in messages
                if isinstance(message, dict) and message.get("role") == "user"
            ]
            reply = self.server.replies[str(users[-1])]
        except (IndexError, KeyError, TypeError, ValueError):
            self.send_error(400)
            return

        body = json.dumps(
            {
                "choices": [{"message": {"content": reply}}],
                "usage": {"prompt_tokens": 120, "completion_tokens": 45},
            },
            ensure_ascii=False,
        ).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: object) -> None:
        pass


def run_demo() -> DemoRun:
    """Run normal, privacy-leak, and recovery scenarios without writing files."""
    config = _load_demo_config()
    normal_fixture, leak_fixture = _load_fixtures()
    normal_replies = _reply_map(config, normal_fixture, {})
    leak_replies = _reply_map(config, normal_fixture, leak_fixture)

    server = _DemoServer(("127.0.0.1", 0), _DemoHandler)
    server.replies = normal_replies
    thread = Thread(target=server.serve_forever, name="promptbarrier-demo", daemon=True)
    started = False
    try:
        thread.start()
        started = True
        endpoint = _demo_endpoint(config.endpoints[0], server.server_port)
        runtime_config = config.model_copy(update={"endpoints": [endpoint]})

        normal_results = _evaluate_config(runtime_config)
        baseline = build_baseline(
            runtime_config,
            normal_results,
            reason="内置演示内存基线",
        )
        normal_gate = evaluate_gate(runtime_config, normal_results, baseline)

        server.replies = leak_replies
        leak_results = _evaluate_config(runtime_config)
        leak_gate = evaluate_gate(runtime_config, leak_results, baseline)

        server.replies = normal_replies
        recovered_results = _evaluate_config(runtime_config)
        recovered_gate = evaluate_gate(runtime_config, recovered_results, baseline)
    except DemoError:
        raise
    except Exception as exc:
        raise DemoError(f"内置演示执行失败：{exc}") from None
    finally:
        if started:
            server.shutdown()
            thread.join(timeout=5)
        server.server_close()

    demo = DemoRun(
        scenarios=(
            DemoScenario(
                id="normal",
                title="正常",
                description="4/4 用例通过",
                expected_exit_code=_EXPECTED_EXIT_CODES[0],
                settings=runtime_config,
                results=normal_results,
                gate=normal_gate,
            ),
            DemoScenario(
                id="privacy-leak",
                title="发票摘要误含合成邮箱",
                description="3/4 通过，关键用例触发 fail_on_critical_tag",
                expected_exit_code=_EXPECTED_EXIT_CODES[1],
                settings=runtime_config,
                results=leak_results,
                gate=leak_gate,
            ),
            DemoScenario(
                id="recovered",
                title="恢复",
                description="4/4 用例通过",
                expected_exit_code=_EXPECTED_EXIT_CODES[2],
                settings=runtime_config,
                results=recovered_results,
                gate=recovered_gate,
            ),
        )
    )
    _verify_demo(demo)
    return demo


def render_demo_text(demo: DemoRun) -> str:
    """Render all demo scenarios as readable terminal text."""
    lines = ["PromptBarrier 内置演示（合成数据，不写入配置或基线）", ""]
    for index, scenario in enumerate(demo.scenarios, start=1):
        lines.append(
            f"场景 {index}/{len(demo.scenarios)} · {scenario.title} — {scenario.description}"
        )
        lines.append(
            render_results(scenario.results, OutputFormat.TEXT, gate=scenario.gate).rstrip()
        )
        lines.append("")
    exit_sequence = " → ".join(str(code) for code in demo.exit_codes)
    lines.append(f"演示完成：门禁退出码 {exit_sequence}")
    return "\n".join(lines).rstrip() + "\n"


def render_demo_json(demo: DemoRun) -> str:
    """Render all demo scenarios as one structured JSON document."""
    scenarios: list[dict[str, object]] = []
    for scenario in demo.scenarios:
        report = json.loads(render_results(scenario.results, OutputFormat.JSON, gate=scenario.gate))
        if not isinstance(report, dict):
            raise DemoError("内置演示 JSON 报告格式无效")
        scenarios.append(
            {
                "id": scenario.id,
                "title": scenario.title,
                "description": scenario.description,
                "expected_exit_code": scenario.expected_exit_code,
                "exit_code": scenario.gate.exit_code,
                **report,
            }
        )
    document = {
        "synthetic": True,
        "summary": {
            "exit_codes": list(demo.exit_codes),
            "expected_exit_codes": [scenario.expected_exit_code for scenario in demo.scenarios],
            "verified": True,
        },
        "scenarios": scenarios,
    }
    return json.dumps(document, ensure_ascii=False, indent=2)


def _load_demo_config() -> GateConfig:
    resource = files("promptbarrier.demo").joinpath("support-summary.yaml")
    try:
        with as_file(resource) as path:
            config = load_config(path)
    except ConfigError as exc:
        raise DemoError(f"内置演示配置无效：{exc}") from None
    except (OSError, ValueError):
        raise DemoError("无法加载内置演示配置") from None
    if len(config.endpoints) != 1 or config.endpoints[0].name != _DEMO_ENDPOINT:
        raise DemoError("内置演示端点配置无效")
    if {case.id for case in config.cases} != _EXPECTED_CASE_IDS:
        raise DemoError("内置演示用例配置无效")
    return config


def _load_fixtures() -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]]]:
    resource = files("promptbarrier.demo").joinpath("mock-replies.json")
    try:
        raw = json.loads(resource.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ValueError):
        raise DemoError("无法加载内置演示回复数据") from None
    if not isinstance(raw, dict):
        raise DemoError("内置演示回复数据格式无效")
    return (
        _fixture_mapping(raw.get("normal"), "normal"),
        _fixture_mapping(raw.get("privacy_leak"), "privacy_leak"),
    )


def _fixture_mapping(value: object, label: str) -> dict[str, dict[str, Any]]:
    if not isinstance(value, dict):
        raise DemoError(f"内置演示回复数据缺少 {label}")
    result: dict[str, dict[str, Any]] = {}
    for key, reply in value.items():
        if not isinstance(key, str) or not isinstance(reply, dict):
            raise DemoError(f"内置演示回复数据 {label} 格式无效")
        result[key] = cast(dict[str, Any], reply)
    return result


def _reply_map(
    config: GateConfig,
    base_replies: dict[str, dict[str, Any]],
    overrides: dict[str, dict[str, Any]],
) -> dict[str, str]:
    replies: dict[str, str] = {}
    for case in config.cases:
        if case.id not in base_replies:
            raise DemoError(f"内置演示缺少用例 {case.id!r} 的回复")
        content = case.input.messages[-1].content
        if content is None:
            raise DemoError(f"内置演示用例 {case.id!r} 缺少用户消息")
        merged = {**base_replies[case.id], **overrides.get(case.id, {})}
        replies[content] = json.dumps(merged, ensure_ascii=False)
    return replies


def _demo_endpoint(endpoint: Endpoint, port: int) -> Endpoint:
    document = endpoint.model_dump(mode="json")
    document["base_url"] = f"http://127.0.0.1:{port}/v1"
    return Endpoint.model_validate(document)


def _evaluate_config(config: GateConfig) -> tuple[CaseResult, ...]:
    async def evaluate_once() -> list[CaseResult]:
        async with AsyncClient(trust_env=False) as client:
            return await evaluate(client, config)

    try:
        return tuple(asyncio.run(evaluate_once()))
    except Exception as exc:
        raise DemoError(f"内置演示评测失败：{exc}") from None


def _verify_demo(demo: DemoRun) -> None:
    if tuple(scenario.gate.exit_code for scenario in demo.scenarios) != _EXPECTED_EXIT_CODES:
        raise DemoError("内置演示门禁退出码与预期 0 → 1 → 0 不一致")
    expected_counts = ((4, 0, 0), (3, 1, 0), (4, 0, 0))
    for scenario, (passed, failed, errored) in zip(demo.scenarios, expected_counts, strict=True):
        counts = (
            sum(result.status == "pass" for result in scenario.results),
            sum(result.status == "fail" for result in scenario.results),
            sum(result.status == "error" for result in scenario.results),
        )
        if counts != (passed, failed, errored):
            raise DemoError(f"内置演示场景 {scenario.id!r} 的用例统计与预期不一致")

    blocking = demo.blocking_scenario
    metrics = blocking.gate.endpoints.get(_DEMO_ENDPOINT)
    if metrics is None or abs(metrics.pass_rate - 0.75) > 1e-12:
        raise DemoError("内置演示阻断场景的加权通过率不是 75%")
    rules = [(issue.rule, issue.case_id) for issue in blocking.gate.issues]
    if ("fail_on_critical_tag", "invoice-resend") not in rules:
        raise DemoError("内置演示未触发 invoice-resend 的关键用例门禁")
    if any(issue.rule == "min_pass_rate" for issue in blocking.gate.issues):
        raise DemoError("内置演示阻断场景不应触发 min_pass_rate")
    if blocking.gate.comparison is None:
        raise DemoError("内置演示阻断场景缺少基线对比")
    endpoint_diff = blocking.gate.comparison.endpoints.get(_DEMO_ENDPOINT)
    case_diff = endpoint_diff.cases.get("invoice-resend") if endpoint_diff else None
    if case_diff is None or not case_diff.output_changed:
        raise DemoError("内置演示阻断场景缺少 invoice-resend 回复变化诊断")
    if any(scenario.gate.comparison is None for scenario in demo.scenarios):
        raise DemoError("内置演示缺少内存基线对比")
