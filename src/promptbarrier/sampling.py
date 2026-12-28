"""Shared rules for repeated sampling and aggregate case acceptance."""

from collections.abc import Sequence
from fractions import Fraction
from typing import Literal

from promptbarrier.models import BaselineCase, Case, Defaults, Thresholds

CaseStatus = Literal["pass", "fail", "flaky", "error"]


def sampled_status(statuses: Sequence[CaseStatus]) -> CaseStatus:
    """Summarize evaluated samples independently of the gate's acceptance threshold."""
    if "error" in statuses:
        return "error"
    passed = statuses.count("pass")
    if passed == len(statuses):
        return "pass"
    return "flaky" if passed else "fail"


def effective_samples(defaults: Defaults, case: Case) -> int:
    """Return the case sample count, falling back to the global default."""
    return case.samples if case.samples is not None else defaults.samples


def rounded_sample_rate(passed: int, total: int) -> float:
    """Round a sample pass rate to two decimals, using half-up rounding."""
    if total <= 0:
        return 0.0
    basis_points = (200 * passed + total) // (2 * total)
    return basis_points / 100


def sample_rate_meets(passed: int, total: int, minimum: float) -> bool:
    """Compare a sample pass rate with a threshold.

    Exact rational comparison is used first. For thresholds below 1 with at most
    two decimal places, a two-decimal rounded rate also counts, so that the
    common threshold 0.67 accepts 2/3 while stricter thresholds stay exact.
    """
    if total <= 0:
        return False
    exact = Fraction(passed, total)
    threshold = Fraction(str(minimum))
    if exact >= threshold:
        return True
    if threshold < 1 and (threshold * 100).denominator == 1:
        basis_points = (200 * passed + total) // (2 * total)
        return basis_points < 100 and Fraction(basis_points, 100) >= threshold
    return False


def is_critical(case: Case) -> bool:
    """Return whether the case carries the critical tag."""
    return "critical" in case.tags


def case_accepted(
    status: CaseStatus,
    passed_samples: int,
    sample_count: int,
    case: Case,
    thresholds: Thresholds,
) -> bool:
    """Return whether a non-error case counts as accepted by gate thresholds."""
    if status == "pass":
        return True
    if status != "flaky" or is_critical(case):
        return False
    return sample_rate_meets(passed_samples, sample_count, thresholds.min_sample_pass_rate)


def baseline_case_counts(record: BaselineCase) -> tuple[int, int]:
    """Return total and passed sample counts for new and legacy baseline records."""
    if record.sample_count is not None and record.passed_samples is not None:
        return record.sample_count, record.passed_samples
    return 1, 1 if record.status == "pass" else 0
