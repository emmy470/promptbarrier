"""Evaluate validated text assertions against completion text."""

from collections.abc import Callable
from dataclasses import dataclass

from promptbarrier.assertions.contains import contains_text, excludes_text
from promptbarrier.assertions.exact import matches_exactly
from promptbarrier.assertions.regex import excludes_regex, matches_regex
from promptbarrier.models import TextAssertion, TextAssertionType


@dataclass(frozen=True, slots=True)
class AssertionResult:
    passed: bool
    reason: str | None = None
    score: float | None = None


_TEXT_ASSERTIONS: dict[TextAssertionType, tuple[Callable[[str, str], bool], str]] = {
    "exact": (matches_exactly, "回复与期望文本不完全一致"),
    "contains": (contains_text, "回复缺少指定文本"),
    "not_contains": (excludes_text, "回复包含禁止文本"),
    "regex": (matches_regex, "回复未匹配指定正则表达式"),
    "not_regex": (excludes_regex, "回复匹配了禁止的正则表达式"),
}


def evaluate_text(assertion: TextAssertion, output: str) -> AssertionResult:
    """Check the rule against the original output text."""
    check, failure_reason = _TEXT_ASSERTIONS[assertion.type]
    passed = check(output, assertion.value)
    return AssertionResult(passed=passed, reason=None if passed else failure_reason)
