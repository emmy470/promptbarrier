"""Check the observed order and JSON arguments of agent tool calls."""

import json
from collections.abc import Sequence

from promptbarrier.assertions import AssertionResult
from promptbarrier.models import ToolCall, ToolSequenceAssertion


def evaluate_tool_sequence(
    assertion: ToolSequenceAssertion, actual: Sequence[ToolCall]
) -> AssertionResult:
    expected = assertion.value
    for index, (wanted, observed) in enumerate(zip(expected, actual, strict=False), start=1):
        step = f"第 {index} 次工具调用"
        if wanted.name != observed.name:
            return AssertionResult(False, f"{step} 期望 {wanted.name!r}，实际 {observed.name!r}")
        if json.dumps(wanted.arguments, sort_keys=True) != json.dumps(
            observed.arguments, sort_keys=True
        ):
            return AssertionResult(False, f"{step} {wanted.name!r} 的参数与预期不同")
    if len(actual) < len(expected):
        return AssertionResult(
            False, f"缺少第 {len(actual) + 1} 次工具调用 {expected[len(actual)].name!r}"
        )
    if len(actual) > len(expected):
        return AssertionResult(
            False, f"多出第 {len(expected) + 1} 次工具调用 {actual[len(expected)].name!r}"
        )
    return AssertionResult(True)
