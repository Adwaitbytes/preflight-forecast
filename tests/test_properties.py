"""Property tests: the scores are proper, copying the baseline earns nothing, and sealing
round-trips any valid payload."""

from __future__ import annotations

import math
import random
from statistics import NormalDist

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from forecast.protocol import ForecastPayload, ProbabilityForecast, QuantileForecast
from forecast.scoring import (
    ResolvedScore,
    brier_score,
    crps_from_quantiles,
    log_score,
    pinball_loss,
    rank_weights,
    rolling_skill,
    softmax_weights,
)
from forecast.sealing import canonical_json, seal, verify_reveal

from .keys import HOTKEY_A

LEVELS = (0.05, 0.1, 0.25, 0.5, 0.75, 0.9, 0.95)
TRUTH = NormalDist(mu=500.0, sigma=40.0)
_RNG = random.Random(20270112)
SAMPLE = tuple(_RNG.gauss(TRUTH.mean, TRUTH.stdev) for _ in range(4000))
TRUE_QUANTILES = tuple(TRUTH.inv_cdf(level) for level in LEVELS)


def mean_crps(values: tuple[float, ...]) -> float:
    return sum(crps_from_quantiles(values, LEVELS, y) for y in SAMPLE) / len(SAMPLE)


def expected_binary(score: str, truth: float, forecast: float) -> float:
    rule = brier_score if score == "brier" else log_score
    return truth * rule(forecast, True) + (1 - truth) * rule(forecast, False)


@settings(max_examples=200)
@given(
    truth=st.floats(0.01, 0.99),
    forecast=st.floats(0.0, 1.0),
    score=st.sampled_from(["brier", "log"]),
)
def test_binary_scores_are_minimised_by_the_true_probability(
    truth: float, forecast: float, score: str
) -> None:
    assert expected_binary(score, truth, truth) <= expected_binary(score, truth, forecast) + 1e-12


@settings(max_examples=200)
@given(
    level=st.floats(0.01, 0.99),
    mu=st.floats(-1e3, 1e3),
    sigma=st.floats(0.1, 100.0),
    z=st.floats(-4.0, 4.0),
)
def test_expected_pinball_is_minimised_at_the_true_quantile(
    level: float, mu: float, sigma: float, z: float
) -> None:
    """Closed form for a normal outcome: E[pinball] = sigma * (pdf(u) + u * cdf(u) - level * u)
    where u is the forecast's standard score; the formula is checked against the code below."""
    std = NormalDist()

    def expected(q: float) -> float:
        u = (q - mu) / sigma
        return sigma * (std.pdf(u) + u * std.cdf(u) - level * u)

    true_q = mu + sigma * std.inv_cdf(level)
    assert expected(true_q) <= expected(mu + sigma * z) + 1e-9


@settings(max_examples=40, deadline=None)
@given(
    shift=st.floats(-3.0, 3.0).filter(lambda s: abs(s) >= 0.15),
    scale=st.floats(0.3, 3.0).filter(lambda k: abs(math.log(k)) >= 0.2),
    which=st.sampled_from(["shift", "scale", "both"]),
)
def test_crps_on_synthetic_data_prefers_the_true_distribution(
    shift: float, scale: float, which: str
) -> None:
    mu, sigma = TRUTH.mean, TRUTH.stdev
    move = shift if which != "scale" else 0.0
    stretch = scale if which != "shift" else 1.0
    wrong = NormalDist(mu + move * sigma, sigma * stretch)
    wrong_quantiles = tuple(wrong.inv_cdf(level) for level in LEVELS)
    assert mean_crps(TRUE_QUANTILES) < mean_crps(wrong_quantiles)


@settings(max_examples=100)
@given(
    losses=st.lists(st.floats(0.0, 1e6), min_size=1, max_size=50),
    jitter=st.floats(-1e-9, 1e-9),
)
def test_copying_the_baseline_scores_about_zero_skill(losses: list[float], jitter: float) -> None:
    exact = [ResolvedScore(block=i, score=loss, baseline=loss) for i, loss in enumerate(losses)]
    assert rolling_skill(exact, now_block=len(losses), half_life_blocks=10).skill == 0.0
    nearly = [
        ResolvedScore(block=i, score=loss + 1.0 + jitter, baseline=loss + 1.0)
        for i, loss in enumerate(losses)
    ]
    assert abs(rolling_skill(nearly, now_block=len(losses), half_life_blocks=10).skill) < 1e-6


@pytest.mark.parametrize("offset", [10.0, 25.0, 60.0])
def test_on_synthetic_data_the_copier_earns_nothing_and_the_truth_wins(offset: float) -> None:
    baseline = tuple(TRUTH.inv_cdf(level) + offset for level in LEVELS)
    history: dict[str, list[ResolvedScore]] = {"copier": [], "honest": []}
    for block, y in enumerate(SAMPLE):
        base = crps_from_quantiles(baseline, LEVELS, y)
        history["copier"].append(ResolvedScore(block, base, base))
        history["honest"].append(
            ResolvedScore(block, crps_from_quantiles(TRUE_QUANTILES, LEVELS, y), base)
        )
    rolled = {
        hotkey: rolling_skill(items, now_block=len(SAMPLE), half_life_blocks=1000).skill
        for hotkey, items in history.items()
    }
    assert rolled["copier"] == 0.0
    assert rolled["honest"] > 0.0
    assert softmax_weights(rolled, temperature=0.1) == {"copier": 0.0, "honest": 1.0}
    assert rank_weights(rolled) == {"copier": 0.0, "honest": 1.0}


skill_maps = st.dictionaries(
    st.text("abcdef", min_size=1, max_size=4),
    st.one_of(st.none(), st.floats(-1.0, 1.0)),
    max_size=30,
)


@given(skills=skill_maps, temperature=st.floats(1e-3, 1e3))
def test_softmax_weights_are_a_distribution_over_positive_skill(
    skills: dict[str, float | None], temperature: float
) -> None:
    weights = softmax_weights(skills, temperature=temperature)
    assert set(weights) == set(skills)
    assert all(w >= 0 for w in weights.values())
    total = sum(weights.values())
    has_positive = any(s is not None and s > 0 for s in skills.values())
    # A skill far below the leader may underflow to zero, but someone always gets weight.
    assert total == pytest.approx(1.0) if has_positive else total == 0.0
    for hotkey, skill in skills.items():
        if skill is None or skill <= 0:
            assert weights[hotkey] == 0.0


@given(skills=skill_maps)
def test_rank_weights_are_monotone_in_skill(skills: dict[str, float | None]) -> None:
    weights = rank_weights(skills)
    assert all(w >= 0 for w in weights.values())
    ranked = [(s, weights[h]) for h, s in skills.items() if s is not None and s > 0]
    for s1, w1 in ranked:
        for s2, w2 in ranked:
            if s1 > s2:
                assert w1 > w2


forecasts = st.one_of(
    st.lists(st.floats(-1e15, 1e15), min_size=1, max_size=20).map(
        lambda values: QuantileForecast(target_id="t", values=tuple(sorted(values)))
    ),
    st.floats(0.0, 1.0).map(lambda p: ProbabilityForecast(target_id="t", probability=p)),
)


@given(
    forecast=forecasts,
    round_id=st.integers(0, 2**64 - 1),
    salt=st.binary(min_size=32, max_size=32),
)
def test_any_valid_payload_seals_and_verifies(
    forecast: QuantileForecast | ProbabilityForecast, round_id: int, salt: bytes
) -> None:
    payload = ForecastPayload(forecasts=(forecast,))
    sealed = seal(payload, hotkey=HOTKEY_A, round_id=round_id, block=1, salt=salt)
    assert verify_reveal(sealed.commitment, sealed.reveal) == payload
    reparsed = ForecastPayload.model_validate_json(canonical_json(payload))
    assert canonical_json(reparsed) == canonical_json(payload)


def test_pinball_closed_form_matches_the_implementation() -> None:
    std = NormalDist()
    level, q = 0.8, 530.0
    u = (q - TRUTH.mean) / TRUTH.stdev
    closed = TRUTH.stdev * (std.pdf(u) + u * std.cdf(u) - level * u)
    sampled = sum(pinball_loss((q,), (level,), y) for y in SAMPLE) / len(SAMPLE)
    assert sampled == pytest.approx(closed, rel=0.05)
