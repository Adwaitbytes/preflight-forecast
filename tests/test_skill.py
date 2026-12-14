"""The section 4 additions to scoring: type-7 quantiles, ratio skill, SE and softmax."""

from __future__ import annotations

import math

import pytest
from hypothesis import given
from hypothesis import strategies as st

from forecast.scoring import (
    ScoringError,
    empirical_quantile,
    ratio_skill,
    softmax_eligible,
    standard_error,
)


def test_type7_quantile_matches_the_textbook() -> None:
    data = [1.0, 2.0, 3.0, 4.0]
    assert empirical_quantile(data, 0.0) == 1.0
    assert empirical_quantile(data, 1.0) == 4.0
    assert empirical_quantile(data, 0.5) == 2.5
    assert empirical_quantile(data, 0.25) == pytest.approx(1.75)
    assert empirical_quantile([4.0, 1.0, 3.0, 2.0], 0.5) == 2.5


@given(st.lists(st.floats(-1e6, 1e6), min_size=1, max_size=40), st.floats(0, 1), st.floats(0, 1))
def test_type7_quantile_is_monotone_in_level(data: list[float], a: float, b: float) -> None:
    lo, hi = sorted((a, b))
    assert empirical_quantile(data, lo) <= empirical_quantile(data, hi) + 1e-9


def test_quantile_errors() -> None:
    with pytest.raises(ScoringError):
        empirical_quantile([], 0.5)
    with pytest.raises(ScoringError):
        empirical_quantile([1.0], 1.5)


def test_ratio_skill_clips_and_floors_the_baseline() -> None:
    assert ratio_skill(1.0, 1.0, eps=1e-6) == 0.0
    assert ratio_skill(0.5, 1.0, eps=1e-6) == 0.5
    assert ratio_skill(10.0, 1.0, eps=1e-6) == -1.0
    assert ratio_skill(0.0, 0.0, eps=1e-6) == 1.0
    assert ratio_skill(1e-6, 0.0, eps=1e-6) == 0.0
    with pytest.raises(ScoringError):
        ratio_skill(-1.0, 1.0, eps=1e-6)
    with pytest.raises(ScoringError):
        ratio_skill(1.0, 1.0, eps=0.0)


def test_standard_error() -> None:
    assert standard_error([0.1]) == math.inf
    assert standard_error([0.1, 0.1, 0.1]) == pytest.approx(0.0, abs=1e-15)
    assert standard_error([0.0, 0.2]) == pytest.approx(math.sqrt(0.02) / math.sqrt(2))


def test_softmax_eligible_matches_the_spec() -> None:
    w = softmax_eligible({3: 0.10, 7: 0.05}, beta=20.0)
    assert w[3] / w[7] == pytest.approx(math.e)
    assert sum(w.values()) == pytest.approx(1.0)
    assert softmax_eligible({}, beta=20.0) == {}


def test_softmax_eligible_does_not_depend_on_insertion_order() -> None:
    a = softmax_eligible({1: 0.3, 2: 0.1, 3: 0.2}, beta=20.0)
    b = softmax_eligible({3: 0.2, 1: 0.3, 2: 0.1}, beta=20.0)
    assert a == b


def test_softmax_eligible_rejects_bad_input() -> None:
    with pytest.raises(ScoringError):
        softmax_eligible({1: 0.1}, beta=0.0)
    with pytest.raises(ScoringError):
        softmax_eligible({1: math.nan}, beta=1.0)
