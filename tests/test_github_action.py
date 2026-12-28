import json
from collections.abc import Callable
from html import unescape
from pathlib import Path

import httpx
import pytest
import yaml

from promptbarrier.assertions import AssertionResult
from promptbarrier.baseline.store import baseline_path, build_baseline, write_baseline
from promptbarrier.config import load_config
from promptbarrier.integrations import github_action
from promptbarrier.report.html import render_html
from promptbarrier.report.markdown import render_markdown_reports
from promptbarrier.report.records import load_reports
from promptbarrier.runner.evaluation import CaseResult
from promptbarrier.runner.executor import ExecutionResult
from promptbarrier.runner.providers import Completion

EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "gate.yaml"


@pytest.fixture
def action_paths(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path, Path]:
    config, output, summary = (tmp_path / name for name in ("gate.yaml", "output", "summary"))
    config.write_bytes(EXAMPLE.read_bytes())
    for name, value in {
        "PROMPTBARRIER_CONFIG": str(config),
        "PROMPTBARRIER_ENDPOINTS": "",
        "PROMPTBARRIER_REQUIRE_BASELINE": "false",
        "GITHUB_OUTPUT": str(output),
        "GITHUB_STEP_SUMMARY": str(summary),
        "RUNNER_TEMP": str(tmp_path),
    }.items():
        monkeypatch.setenv(name, value)
    return config, output, summary


def mock_http(
    monkeypatch: pytest.MonkeyPatch, respond: Callable[[httpx.Request], httpx.Response]
) -> None:
    monkeypatch.setattr(
        github_action,
        "AsyncClient",
        lambda: httpx.AsyncClient(transport=httpx.MockTransport(respond)),
    )


def read_outputs(output: Path) -> dict[str, str]:
    return dict(line.split("=", 1) for line in output.read_text(encoding="utf-8").splitlines())


def completion(reply: str) -> httpx.Response:
    return httpx.Response(200, json={"choices": [{"message": {"content": reply}}]})


@pytest.mark.parametrize(
    ("scenario", "code", "counts", "detail"),
    [
        (
            "pass",
            "0",
            "通过 2 · 失败 0 · 错误 0",
            "| local-demo | order-summary-valid-json | PASS |",
        ),
        (
            "block",
            "1",
            "通过 1 · 失败 1 · 错误 0",
            "| local-demo | order-summary-valid-json | FAIL |",
        ),
        ("error", "3", "通过 0 · 失败 0 · 错误 2", "返回 HTTP 403"),
    ],
)
def test_action_writes_report_and_summary_before_enforcing_gate(
    action_paths: tuple[Path, Path, Path],
    monkeypatch: pytest.MonkeyPatch,
    scenario: str,
    code: str,
    counts: str,
    detail: str,
) -> None:
    _, output, summary = action_paths
    calls: list[httpx.Request] = []

    def respond(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        if scenario == "error":
            return httpx.Response(403, text="SYNTHETIC-RAW-REPLY")
        if json.loads(request.content)["messages"][0]["role"] == "user":
            return completion("7 天")
        if scenario == "block":
            return completion("SYNTHETIC-RAW-REPLY")
        return completion('{"order_id":"DEMO-12","total":199.5}')

    mock_http(monkeypatch, respond)
    github_action.main()

    outputs = read_outputs(output)
    assert len(calls) == 2
    assert outputs["exit-code"] == code
    assert Path(outputs["report-path"]).read_bytes() == summary.read_bytes()
    assert Path(outputs["summary-path"]).read_bytes() == summary.read_bytes()
    report = summary.read_text(encoding="utf-8")
    assert counts in report and detail in report and f"门禁退出码 `{code}`" in report
    assert "SYNTHETIC-RAW-REPLY" not in report
    source = Path(outputs["json-path"])
    html = Path(outputs["html-path"]).read_text(encoding="utf-8")
    assert "SYNTHETIC-RAW-REPLY" not in source.read_text(encoding="utf-8") + html
    saved = load_reports(source)
    assert render_html(saved) + "\n" == html and f"门禁退出码 {code}" in html
    assert render_markdown_reports(saved) + "\n" == report


@pytest.mark.parametrize(
    ("endpoints", "required", "diagnostic"),
    [
        ("", "true", "请先执行 baseline update"),
        ("", "yes", "require_baseline 须为 true 或 false"),
        ("candidate", "false", "非空 JSON 字符串数组"),
        ("[]", "false", "非空 JSON 字符串数组"),
        ('["local-demo", 1]', "false", "非空 JSON 字符串数组"),
        ('["local-demo", "local-demo"]', "false", "包含重复端点名称"),
        ('["local-demo", "unknown"]', "false", "未配置端点 'unknown'"),
    ],
)
def test_action_reports_invalid_inputs_without_requesting_endpoint(
    action_paths: tuple[Path, Path, Path],
    monkeypatch: pytest.MonkeyPatch,
    endpoints: str,
    required: str,
    diagnostic: str,
) -> None:
    _, output, summary = action_paths
    monkeypatch.setenv("PROMPTBARRIER_ENDPOINTS", endpoints)
    monkeypatch.setenv("PROMPTBARRIER_REQUIRE_BASELINE", required)
    mock_http(monkeypatch, lambda _: pytest.fail("评测参数无效时不应发起 HTTP 请求"))

    github_action.main()

    outputs = read_outputs(output)
    assert outputs["exit-code"] == "2"
    saved = load_reports(Path(outputs["json-path"]))
    html = Path(outputs["html-path"]).read_text(encoding="utf-8")
    assert render_html(saved) + "\n" == html and "门禁退出码 2" in html
    assert diagnostic in unescape(html)
    report = unescape(summary.read_text(encoding="utf-8"))
    assert "门禁退出码 `2`" in report and diagnostic in report


def test_action_compares_selected_endpoints_and_can_use_an_unselected_judge(
    action_paths: tuple[Path, Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    config_file, output, summary = action_paths
    document = yaml.safe_load(config_file.read_text(encoding="utf-8"))
    example = document["endpoints"][0]
    document["endpoints"] = [
        {**example, "name": name, "model": name} for name in ("candidate", "reference", "judge")
    ]
    case = document["cases"][0]
    case["assert"] = {
        "type": "llm_judge",
        "endpoint": "judge",
        "rubric": "合成回复是否说明金额",
        "min_score": 0.5,
    }
    document["cases"] = [case]
    config_file.write_text(yaml.safe_dump(document, allow_unicode=True), encoding="utf-8")
    config = load_config(config_file)
    previous = build_baseline(
        config,
        [
            CaseResult(
                ExecutionResult(case["id"], endpoint.name, 1, 10, Completion("历史"), None),
                "pass",
                assertion=AssertionResult(True),
            )
            for endpoint in config.endpoints
        ],
    )
    write_baseline(baseline_path(config_file, config), previous)
    monkeypatch.setenv("PROMPTBARRIER_ENDPOINTS", '["reference", "candidate"]')
    monkeypatch.setenv("PROMPTBARRIER_REQUIRE_BASELINE", "true")
    called_models = []

    def respond(request: httpx.Request) -> httpx.Response:
        model = json.loads(request.content)["model"]
        called_models.append(model)
        return completion('{"score": 1}' if model == "judge" else "199.50 元")

    mock_http(monkeypatch, respond)
    github_action.main()

    assert sorted(called_models) == ["candidate", "judge", "judge", "reference"]
    assert read_outputs(output)["exit-code"] == "0"
    report = summary.read_text(encoding="utf-8")
    assert "通过 2 · 失败 0 · 错误 0" in report
    assert "| candidate | 100.00%（基线 100.00%" in report
    assert "| reference | 100.00%（基线 100.00%" in report
    assert "| judge |" not in report


def test_long_report_keeps_complete_utf8_rows_and_full_file(
    action_paths: tuple[Path, Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    _, output, summary = action_paths
    row = "| 评测端点 | 用例 | PASS |\n"
    report = "通过 5000 · 失败 0 · 错误 0\n\n" + row * 5000
    monkeypatch.setenv("PROMPTBARRIER_REQUIRE_BASELINE", "true")
    monkeypatch.setattr(
        github_action, "render_results", lambda *args, **kwargs: report.rstrip("\n")
    )

    github_action.main()

    outputs = read_outputs(output)
    assert Path(outputs["report-path"]).read_text(encoding="utf-8") == report
    assert Path(outputs["summary-path"]).read_bytes() == summary.read_bytes()
    assert summary.stat().st_size <= 60_000
    preview = summary.read_text(encoding="utf-8")
    head, note = preview.split("\n\n> ")
    assert head.endswith(row.rstrip("\n")) and report.startswith(head)
    assert "完整报告" in note


def test_action_summary_includes_multi_assertion_details_without_raw_reply(
    action_paths: tuple[Path, Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    config_file, output, summary = action_paths
    document = yaml.safe_load(config_file.read_text(encoding="utf-8"))
    document["cases"] = [
        {
            "id": "multi-action",
            "input": {"messages": [{"role": "user", "content": "multi-action"}]},
            "assert": [
                {"type": "contains", "value": "OK"},
                {"type": "not_regex", "value": "FORBIDDEN"},
                {"type": "exact", "value": "EXPECTED"},
            ],
        }
    ]
    config_file.write_text(
        yaml.safe_dump(document, allow_unicode=True, sort_keys=False), encoding="utf-8"
    )
    raw_reply = "OK SYNTHETIC-RAW-REPLY"
    mock_http(monkeypatch, lambda _: completion(raw_reply))

    github_action.main()

    assert read_outputs(output)["exit-code"] == "1"
    report = unescape(summary.read_text(encoding="utf-8"))
    assert "### 逐断言结果" in report
    assert "| local-demo | multi-action | 1 | contains | PASS |" in report
    assert "| local-demo | multi-action | 2 | not_regex | PASS |" in report
    assert "| local-demo | multi-action | 3 | exact | FAIL |" in report
    assert "回复与期望文本不完全一致" in report
    assert raw_reply not in report
