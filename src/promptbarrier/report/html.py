"""Self-contained HTML reports with static markup and native disclosure controls."""

from base64 import b64encode
from collections.abc import Sequence
from html import escape
from importlib.resources import files

from promptbarrier.baseline.diff import GateResult
from promptbarrier.gui_dashboard import (
    GATE_STATUS_LABELS,
    STATUS_LABELS,
    format_cost,
    format_cost_delta,
    format_latency,
    format_latency_delta,
    format_percent,
    format_percent_delta,
    status_segments,
)
from promptbarrier.report.common import single_line
from promptbarrier.report.records import CaseRecord, DemoScenarioReport, Observation, Report


def _text(value: str) -> str:
    return escape(single_line(value))


def render_html(reports: Sequence[Report]) -> str:
    assets = files("promptbarrier")
    logo = b64encode((assets / "assets" / "promptbarrier.png").read_bytes()).decode("ascii")
    stylesheet = (assets / "report" / "report.css").read_text(encoding="utf-8")
    title = "合成演示" if isinstance(reports[0], DemoScenarioReport) else "评测报告"
    links = "".join(
        f'<a href="#run-{index}">{_text(item.title)}</a>'
        for index, item in enumerate(reports)
        if isinstance(item, DemoScenarioReport)
    )
    navigation = f'<nav aria-label="演示场景">{links}</nav>' if links else ""
    sections = "\n".join(_section(report, index) for index, report in enumerate(reports))
    return f"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; img-src data:;
style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
<title>promptbarrier {title}</title>
<style>{stylesheet}</style>
</head>
<body>
<header><div class="wrap">
<img width="36" height="36" alt="" src="data:image/png;base64,{logo}">
<h1>promptbarrier <span>{title}</span></h1>{navigation}
</div></header>
<main class="wrap">{sections}</main>
</body>
</html>"""


def _section(report: Report, index: int) -> str:
    gate = report.gate
    lines = [f'<section id="run-{index}">']
    if isinstance(report, DemoScenarioReport):
        lines.append(f'<p class="scenario">{_text(report.title)}</p>')
    lines.append('<div class="overview">')
    if gate is None:
        lines.append("<h2>评测结果</h2>")
    else:
        code = gate.exit_code
        verdict = GATE_STATUS_LABELS[code]
        if code in (0, 1):
            verdict = "门禁" + verdict
        lines.append(
            f'<div><h2 class="gate-{code}">{verdict}</h2>'
            f'<span class="exit">门禁退出码 {code}</span></div>'
        )
    counts = []
    bar = []
    for status, label, count, color in status_segments(report.summary):
        if status in report.summary:
            counts.append(
                f'<div><dt><i style="background:{color}"></i>{label}</dt><dd>{count}</dd></div>'
            )
        if count:
            bar.append(f'<span style="flex:{count};background:{color}"></span>')
    lines.append(f'<dl class="counts">{"".join(counts)}</dl></div>')
    if bar:
        lines.append(f'<div class="bar" aria-hidden="true">{"".join(bar)}</div>')
    if gate and gate.issues:
        lines.append('<h3>门禁诊断</h3><ul class="issues">')
        for issue in gate.issues:
            label = "失败" if issue.level == "fail" else "告警"
            location = " / ".join(_text(s) for s in (issue.endpoint, issue.case_id) if s)
            lines.append(
                f'<li><span class="badge {issue.level}">{label}</span>'
                f"<div><code>{_text(issue.rule)}</code> <small>{location}</small>"
                f"<p>{_text(issue.message)}</p></div></li>"
            )
        lines.append("</ul>")
    if gate and gate.endpoints:
        lines.append(_endpoints(gate))
    if report.results:
        lines.append('<div class="cases">')
        if 0 < report.summary["pass"] < len(report.results):
            lines.append(
                f'<input type="checkbox" id="filter-{index}">'
                f'<label for="filter-{index}">仅看未通过用例</label>'
            )
        lines.append(f"<h3>用例结果 <small>{len(report.results)} 项</small></h3>")
        lines.append('<div class="list">')
        lines.extend(_case(case, gate) for case in report.results)
        lines.append("</div></div>")
    lines.append("</section>")
    return "\n".join(lines)


def _endpoints(gate: GateResult) -> str:
    lines = ["<h3>端点汇总</h3>"]
    differences = gate.comparison.endpoints if gate.comparison else {}
    for name, metrics in gate.endpoints.items():
        diff = differences.get(name)
        previous = diff.baseline if diff else None
        deltas = ("", "", "")
        if diff and previous:
            deltas = (
                f"基线 {format_percent(previous.pass_rate)} · "
                f"{format_percent_delta(diff.pass_rate_delta)}",
                f"基线 {format_latency(previous.p95_latency_ms)} · "
                f"{format_latency_delta(diff.p95_latency_delta_ms)}",
                f"基线 {format_cost(previous.total_cost_usd)} · "
                f"{format_cost_delta(diff.total_cost_delta_usd, diff.total_cost_increase_pct)}",
            )
        values = (
            ("加权通过率", format_percent(metrics.pass_rate)),
            ("P95 延迟", format_latency(metrics.p95_latency_ms)),
            ("估算总费用", format_cost(metrics.total_cost_usd)),
        )
        lines.append(f'<div class="endpoint"><h4>{_text(name)}</h4><dl>')
        for (label, value), delta in zip(values, deltas, strict=True):
            note = f"<small>{delta}</small>" if delta else ""
            lines.append(f"<div><dt>{label}</dt><dd>{value}{note}</dd></div>")
        lines.append("</dl></div>")
    return "\n".join(lines)


def _case(case: CaseRecord, gate: GateResult | None) -> str:
    status = case.status
    opened = "" if status == "pass" else " open"
    duration = ("均值 " if case.samples else "") + format_latency(case.latency_ms)
    lines = [
        f'<details class="case-{status}"{opened}><summary>',
        f'<span class="badge {status}">{STATUS_LABELS[status]}</span>',
        f"<code>{_text(case.case_id)}</code><small>{_text(case.endpoint)}</small>",
        f"<span>样本通过 {case.sample_fraction}</span><span>{duration}</span>",
        '</summary><div class="detail">',
    ]
    if case.expect == "fail":
        lines.append("<p>用例预期断言失败</p>")
    if gate and gate.comparison:
        endpoint = gate.comparison.endpoints.get(case.endpoint)
        diff = endpoint.cases.get(case.case_id) if endpoint else None
        if diff and diff.baseline:
            change = "已变化" if diff.output_changed else "未变化"
            lines.append(
                f"<p>基线 {STATUS_LABELS[diff.baseline.status]} · 回复指纹{change} · "
                f"耗时差 {format_latency_delta(diff.latency_delta_ms)} · "
                f"费用差 {format_cost(diff.cost_delta_usd, signed=True)}</p>"
            )
        elif diff and diff.change == "added":
            lines.append("<p>新增用例</p>")
    for number, sample in enumerate(case.observations, 1):
        lines.append(_observation(sample, number, len(case.observations)))
    lines.append("</div></details>")
    return "\n".join(lines)


def _observation(item: Observation, number: int, total: int) -> str:
    meta: list[str] = []
    if total > 1:
        meta.extend(
            [f"样本 {number}/{total}", STATUS_LABELS[item.status], format_latency(item.latency_ms)]
        )
    if item.tokens:
        for label, count in (("输入", item.tokens.input), ("输出", item.tokens.output)):
            if count is not None:
                meta.append(f"{label} {count} token")
    lines = [f"<small>{' · '.join(meta)}</small>"] if meta else []
    if item.reason and not any(result.reason == item.reason for result in item.assertions):
        lines.append(f'<p class="reason">{_text(item.reason)}</p>')
    for outcome in item.assertions:
        score = f"得分 {outcome.score:g}" if outcome.score is not None else ""
        kind = f"（{_text(outcome.error_kind)}）" if outcome.error_kind else ""
        lines.append(
            f'<div class="assertion"><code>断言 {outcome.number} · {_text(outcome.type)}</code>'
            f'<b class="{outcome.status}">{outcome.status.upper()}{kind}</b>'
            f"<span>{score} {_text(outcome.reason or '')}</span></div>"
        )
    return "\n".join(lines)
