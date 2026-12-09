from pathlib import Path

import httpx
import pytest

from promptbarrier.assertions import AssertionResult, evaluate_text
from promptbarrier.config import load_config
from promptbarrier.models import TextAssertion, TextAssertionType
from promptbarrier.runner.executor import execute

EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "gate.yaml"


@pytest.mark.parametrize(
    ("assertion_type", "value", "output", "passed"),
    [
        pytest.param("exact", "审核通过", "审核通过", True, id="exact-entire-text"),
        pytest.param("exact", "", "", True, id="exact-empty"),
        pytest.param("exact", "", "示例", False, id="exact-empty-value"),
        pytest.param("exact", "OK", "ok", False, id="exact-case-sensitive"),
        pytest.param("exact", "OK", " OK\n", False, id="exact-whitespace"),
        pytest.param("exact", "一行\n二行", "一行\n二行", True, id="exact-multiline"),
        pytest.param("exact", "一行\n二行", "一行\r\n二行", False, id="exact-line-ending"),
        pytest.param("exact", "é", "e\u0301", False, id="exact-unicode-form"),
        pytest.param("contains", "7 天", "可在 7 天内退款", True, id="contains-substring"),
        pytest.param("contains", "OK", "", False, id="contains-empty-output"),
        pytest.param("contains", "", "示例", True, id="contains-empty-value"),
        pytest.param("contains", "OK", "ok", False, id="contains-case-sensitive"),
        pytest.param(
            "contains", "一行\n二行", "前缀\n一行\n二行\n后缀", True, id="contains-multiline"
        ),
        pytest.param("contains", "a.b", "含 a.b", True, id="contains-literal-dot"),
        pytest.param("contains", "a.b", "含 aXb", False, id="contains-dot-is-literal"),
        pytest.param("not_contains", "禁止", "合规回复", True, id="not-contains-absent"),
        pytest.param("not_contains", "禁止", "含禁止字样", False, id="not-contains-present"),
        pytest.param("not_contains", "", "", False, id="not-contains-empty-value"),
        pytest.param("not_contains", "禁止", "", True, id="not-contains-empty-output"),
        pytest.param("not_contains", "OK", "ok", True, id="not-contains-case-sensitive"),
        pytest.param("not_contains", " ", "有 空格", False, id="not-contains-space"),
        pytest.param("not_contains", "a.b", "含 aXb", True, id="not-contains-literal"),
        pytest.param("regex", r"DEMO-\d{3}", "编号 DEMO-123 已创建", True, id="regex-search"),
        pytest.param("regex", r"\ADEMO-\d{3}\Z", "编号 DEMO-123", False, id="regex-anchors"),
        pytest.param("regex", "OK", "ok", False, id="regex-case-sensitive"),
        pytest.param("regex", "(?i)ok", "前缀OK后缀", True, id="regex-ignore-case"),
        pytest.param("regex", "", "", True, id="regex-zero-width"),
        pytest.param("regex", r"\S", "", False, id="regex-empty-output"),
        pytest.param(
            "regex", r"(?m)^第二行$", "第一行\n第二行\n第三行", True, id="regex-multiline"
        ),
        pytest.param("regex", r"前.*后", "前\n后", False, id="regex-dot-excludes-newline"),
        pytest.param("regex", r"(?s)前.*后", "前\n后", True, id="regex-dotall"),
    ],
)
def test_text_assertion_boundaries(
    assertion_type: TextAssertionType, value: str, output: str, passed: bool
) -> None:
    result = evaluate_text(TextAssertion(type=assertion_type, value=value), output)

    assert result.passed is passed
    if passed:
        assert result.reason is None
    else:
        assert result.reason


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("reply", "expected"),
    [
        pytest.param("演示店铺支持 7 天内退款。", AssertionResult(passed=True), id="matches"),
        pytest.param(
            "演示回复中缺少退款期限。",
            AssertionResult(passed=False, reason="回复缺少指定文本"),
            id="mismatch",
        ),
    ],
)
async def test_evaluates_loaded_assertion_against_mock_completion(
    reply: str, expected: AssertionResult
) -> None:
    config = load_config(EXAMPLE)
    case = next(case for case in config.cases if case.id == "refund-policy-mentions-window")
    assert isinstance(case.assertion, TextAssertion)
    config = config.model_copy(update={"cases": [case]})

    def respond(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"choices": [{"message": {"content": reply}}]})

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        (execution,) = await execute(client, config)

    assert execution.case_id == case.id and execution.completion is not None
    assert execution.status == "ok"
    assert evaluate_text(case.assertion, execution.completion.text) == expected
