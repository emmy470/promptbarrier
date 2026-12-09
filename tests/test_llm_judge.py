import pytest

from promptbarrier.models import JudgeAssertion
from promptbarrier.runner.llm_judge import evaluate_judge
from promptbarrier.runner.providers import ProviderResponseError


@pytest.fixture
def judge() -> JudgeAssertion:
    return JudgeAssertion(
        type="llm_judge", endpoint="review", rubric="Check the answer", min_score=0.8
    )


@pytest.mark.parametrize(
    ("output", "score", "passed"),
    [(' {"score": 0.8}\n', 0.8, True), ('{"score": 1}', 1.0, True), ('{"score": 0}', 0.0, False)],
)
def test_numeric_score_uses_an_inclusive_threshold(
    judge: JudgeAssertion, output: str, score: float, passed: bool
) -> None:
    result = evaluate_judge(judge, output)

    assert result.passed is passed
    assert result.score == score
    if not passed:
        assert result.reason and "0.8" in result.reason


@pytest.mark.parametrize(
    "output",
    [
        "{}",
        "[1]",
        '{"score":"0.8"}',
        '{"score":true}',
        '{"score":-0.1}',
        '{"score":1.1}',
        '{"score":NaN}',
        '{"score":0,"score":1}',
        "synthetic confidential reply",
    ],
)
def test_invalid_scores_are_response_errors(judge: JudgeAssertion, output: str) -> None:
    with pytest.raises(ProviderResponseError, match="评审端点 review") as caught:
        evaluate_judge(judge, output)

    assert "synthetic confidential reply" not in str(caught.value)
