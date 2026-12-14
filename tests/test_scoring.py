from __future__ import annotations

import math

import pytest

from forecast.scoring import (
    BurnIn,
    ResolvedScore,
    RollingSkill,
    ScoringError,
    apply_burn_in,
    brier_score,
    check_quantiles,
    crps_from_quantiles,
    log_score,
    pinball_loss,
    quantile_weights,
    rank_weights,
    rolling_skill,
    skill_score,
    softmax_weights,
)

LEVELS = (0.1, 0.5, 0.9)


class TestQuantileChecks:
    @pytest.mark.parametrize(
        ("values", "levels"),
        [
            ((), ()),
            ((1.0,), (0.1, 0.5)),
            ((1.0, 0.0), (0.1, 0.5)),
            ((0.0, 1.0), (0.5, 0.5)),
            ((0.0, 1.0), (0.5, 0.1)),
            ((0.0, 1.0), (0.0, 0.5)),
            ((0.0, 1.0), (0.5, 1.0)),
            ((0.0, math.nan), (0.1, 0.5)),
            ((0.0, math.inf), (0.1, 0.5)),
        ],
    )
    def test_rejects(self, values: tuple[float, ...], levels: tuple[float, ...]) -> None:
        with pytest.raises(ScoringError):
            check_quantiles(values, levels)

    def test_accepts_ties(self) -> None:
        check_quantiles((1.0, 1.0, 2.0), LEVELS)


class TestPinball:
    def test_single_level_matches_definition(self) -> None:
        assert pinball_loss((10.0,), (0.9,), 15.0) == pytest.approx(0.9 * 5)
        assert pinball_loss((10.0,), (0.9,), 5.0) == pytest.approx(0.1 * 5)

    def test_perfect_point_mass_scores_zero(self) -> None:
        assert pinball_loss((3.0, 3.0, 3.0), LEVELS, 3.0) == 0.0

    def test_mean_across_levels(self) -> None:
        expected = (0.1 * 4 + 0.5 * 2 + 0.1 * 1) / 3
        assert pinball_loss((1.0, 3.0, 6.0), LEVELS, 5.0) == pytest.approx(expected)

    def test_bounds_clip_forecast_and_outcome(self) -> None:
        clipped = pinball_loss((-100.0, 0.0, 1.0), LEVELS, -50.0, bounds=(0.0, 10.0))
        assert clipped == pytest.approx(pinball_loss((0.0, 0.0, 1.0), LEVELS, 0.0))

    def test_rejects_bad_bounds_and_outcome(self) -> None:
        with pytest.raises(ScoringError):
            pinball_loss((1.0, 2.0, 3.0), LEVELS, 1.0, bounds=(5.0, 5.0))
        with pytest.raises(ScoringError):
            pinball_loss((1.0, 2.0, 3.0), LEVELS, math.nan)


class TestCrps:
    def test_weights_partition_the_unit_interval(self) -> None:
        weights = quantile_weights((0.05, 0.25, 0.5, 0.75, 0.95))
        assert sum(weights) == pytest.approx(1.0)
        assert weights == pytest.approx([0.15, 0.225, 0.25, 0.225, 0.15])

    def test_single_median_is_absolute_error(self) -> None:
        # One level at 0.5 owns all of [0, 1]: 2 * 0.5 * |y - m| = |y - m|.
        assert crps_from_quantiles((4.0,), (0.5,), 7.0) == pytest.approx(3.0)

    def test_perfect_point_mass_scores_zero(self) -> None:
        assert crps_from_quantiles((2.0, 2.0, 2.0), LEVELS, 2.0) == 0.0

    def test_approaches_the_normal_closed_form(self) -> None:
        from statistics import NormalDist

        dist = NormalDist(0.0, 1.0)
        levels = tuple((i + 0.5) / 199 for i in range(199))
        values = tuple(dist.inv_cdf(level) for level in levels)
        y = 0.7
        closed = y * (2 * dist.cdf(y) - 1) + 2 * dist.pdf(y) - 1 / math.sqrt(math.pi)
        assert crps_from_quantiles(values, levels, y) == pytest.approx(closed, rel=0.02)

    def test_wider_miss_scores_worse(self) -> None:
        near = crps_from_quantiles((4.0, 5.0, 6.0), LEVELS, 5.5)
        far = crps_from_quantiles((14.0, 15.0, 16.0), LEVELS, 5.5)
        assert far > near

    def test_bounds_clip(self) -> None:
        assert crps_from_quantiles((-5.0, 0.0, 5.0), LEVELS, -1.0, bounds=(0.0, 1.0)) == pytest.approx(
            crps_from_quantiles((0.0, 0.0, 1.0), LEVELS, 0.0)
        )


class TestProbabilityScores:
    def test_brier(self) -> None:
        assert brier_score(0.8, True) == pytest.approx(0.04)
        assert brier_score(0.8, False) == pytest.approx(0.64)

    def test_log_score(self) -> None:
        assert log_score(0.8, True) == pytest.approx(-math.log(0.8))
        assert log_score(0.8, False) == pytest.approx(-math.log(0.2))

    def test_certainty_and_wrong_is_finite(self) -> None:
        assert log_score(0.0, True) == pytest.approx(-math.log(1e-6))
        assert log_score(1.0, False, eps=1e-3) == pytest.approx(-math.log(1e-3))
        assert brier_score(1.0, False, eps=0.01) == pytest.approx(0.99**2)

    @pytest.mark.parametrize("p", [-0.1, 1.1, math.nan])
    def test_rejects_invalid_probability(self, p: float) -> None:
        with pytest.raises(ScoringError):
            brier_score(p, True)
        with pytest.raises(ScoringError):
            log_score(p, True)

    @pytest.mark.parametrize("eps", [0.0, 0.5, -1.0])
    def test_rejects_invalid_eps(self, eps: float) -> None:
        with pytest.raises(ScoringError):
            log_score(0.5, True, eps=eps)


class TestSkill:
    def test_better_than_baseline_is_positive(self) -> None:
        assert skill_score(0.5, 2.0) == pytest.approx(0.75)

    def test_equal_to_baseline_is_zero(self) -> None:
        assert skill_score(1.3, 1.3) == 0.0

    def test_worse_is_negative_and_floored(self) -> None:
        assert skill_score(3.0, 2.0) == pytest.approx(-0.5)
        assert skill_score(100.0, 2.0) == -1.0
        assert skill_score(100.0, 2.0, floor=-100.0) == pytest.approx(-49.0)

    def test_zero_baseline(self) -> None:
        assert skill_score(0.0, 0.0) == 0.0
        assert skill_score(0.1, 0.0) == -1.0

    @pytest.mark.parametrize(("score", "baseline"), [(-1.0, 1.0), (1.0, -1.0), (math.inf, 1.0), (1.0, math.nan)])
    def test_rejects_invalid_losses(self, score: float, baseline: float) -> None:
        with pytest.raises(ScoringError):
            skill_score(score, baseline)


class TestRollingSkill:
    def test_empty_history(self) -> None:
        assert rolling_skill([], now_block=100, half_life_blocks=10) == RollingSkill(0.0, 0, 0.0)

    def test_skill_of_decayed_sums(self) -> None:
        history = [
            ResolvedScore(block=90, score=1.0, baseline=4.0),
            ResolvedScore(block=100, score=3.0, baseline=2.0),
        ]
        rolled = rolling_skill(history, now_block=100, half_life_blocks=10)
        # Weights 0.5 and 1: 1 - (0.5 + 3) / (2 + 2).
        assert rolled.skill == pytest.approx(1 - 3.5 / 4.0)
        assert rolled.effective == pytest.approx(1.5)
        assert rolled.resolved == 2

    def test_one_quiet_outcome_does_not_swamp_the_record(self) -> None:
        """Per-forecast ratios would give mean((1 - 2) + 0.5 * 9) / 10 at best; sums stay positive."""
        history = [ResolvedScore(block=b, score=1.0, baseline=2.0) for b in range(9)]
        history.append(ResolvedScore(block=9, score=0.2, baseline=0.0001))
        assert rolling_skill(history, now_block=9, half_life_blocks=1e9).skill == pytest.approx(
            1 - 9.2 / 18.0001
        )

    def test_recent_form_dominates(self) -> None:
        old_good = [ResolvedScore(block=b, score=0.2, baseline=1.0) for b in range(0, 100)]
        new_bad = [ResolvedScore(block=b, score=1.2, baseline=1.0) for b in range(900, 1000)]
        rolled = rolling_skill(old_good + new_bad, now_block=1000, half_life_blocks=50)
        assert rolled.skill == pytest.approx(-0.2, abs=1e-3)

    def test_floor_applies_to_the_aggregate(self) -> None:
        history = [ResolvedScore(block=1, score=50.0, baseline=1.0)]
        assert rolling_skill(history, now_block=1, half_life_blocks=10).skill == -1.0
        assert rolling_skill(history, now_block=1, half_life_blocks=10, floor=-100.0).skill == -49.0

    def test_ancient_history_underflows_to_no_evidence(self) -> None:
        history = [ResolvedScore(block=0, score=0.1, baseline=1.0)]
        rolled = rolling_skill(history, now_block=10**9, half_life_blocks=1)
        assert rolled == RollingSkill(skill=0.0, resolved=1, effective=0.0)

    @pytest.mark.parametrize(
        ("item", "now", "half_life"),
        [
            (ResolvedScore(block=101, score=0.1, baseline=1.0), 100, 10.0),
            (ResolvedScore(block=1, score=0.1, baseline=1.0), 100, 0.0),
            (ResolvedScore(block=1, score=math.nan, baseline=1.0), 100, 5.0),
            (ResolvedScore(block=1, score=0.1, baseline=math.inf), 100, 5.0),
            (ResolvedScore(block=1, score=-0.1, baseline=1.0), 100, 5.0),
        ],
    )
    def test_rejects_bad_input(self, item: ResolvedScore, now: int, half_life: float) -> None:
        with pytest.raises(ScoringError):
            rolling_skill([item], now_block=now, half_life_blocks=half_life)


class TestBurnIn:
    SKILLS = {  # noqa: RUF012  # read only
        "veteran": RollingSkill(skill=0.4, resolved=30, effective=20.0),
        "newcomer": RollingSkill(skill=0.9, resolved=2, effective=2.0),
    }

    def test_zero_policy_excludes_newcomers(self) -> None:
        out = apply_burn_in(self.SKILLS, min_resolved=10, policy=BurnIn.ZERO)
        assert out == {"veteran": 0.4, "newcomer": None}

    def test_neutral_policy_puts_newcomers_at_parity(self) -> None:
        out = apply_burn_in(self.SKILLS, min_resolved=10, policy=BurnIn.NEUTRAL)
        assert out == {"veteran": 0.4, "newcomer": 0.0}

    def test_threshold_is_inclusive(self) -> None:
        out = apply_burn_in(self.SKILLS, min_resolved=2, policy=BurnIn.ZERO)
        assert out["newcomer"] == 0.9

    def test_burned_in_newcomer_earns_nothing(self) -> None:
        for policy in BurnIn:
            weights = softmax_weights(apply_burn_in(self.SKILLS, min_resolved=10, policy=policy), temperature=0.1)
            assert weights == {"veteran": 1.0, "newcomer": 0.0}

    def test_rejects_negative_threshold(self) -> None:
        with pytest.raises(ScoringError):
            apply_burn_in(self.SKILLS, min_resolved=-1, policy=BurnIn.ZERO)


class TestSoftmaxWeights:
    def test_sums_to_one_over_positive_skill(self) -> None:
        weights = softmax_weights({"a": 0.3, "b": 0.1, "c": -0.2, "d": None, "e": 0.0}, temperature=0.1)
        assert sum(weights.values()) == pytest.approx(1.0)
        assert weights["c"] == weights["d"] == weights["e"] == 0.0
        assert weights["a"] > weights["b"] > 0

    def test_matches_expm1_ratio(self) -> None:
        weights = softmax_weights({"a": 0.3, "b": 0.1}, temperature=0.2)
        ratio = math.expm1(0.3 / 0.2) / math.expm1(0.1 / 0.2)
        assert weights["a"] / weights["b"] == pytest.approx(ratio)

    def test_tiny_positive_skill_still_earns(self) -> None:
        assert softmax_weights({"a": 2e-31}, temperature=1.0) == {"a": 1.0}

    def test_no_cliff_at_zero(self) -> None:
        weights = softmax_weights({"a": 0.5, "tiny": 1e-9}, temperature=0.1)
        assert weights["tiny"] < 1e-6

    def test_no_positive_skill_gives_all_zero(self) -> None:
        assert softmax_weights({"a": -0.1, "b": 0.0, "c": None}, temperature=1.0) == {"a": 0.0, "b": 0.0, "c": 0.0}
        assert softmax_weights({}, temperature=1.0) == {}

    def test_tiny_temperature_does_not_overflow(self) -> None:
        weights = softmax_weights({"a": 0.9, "b": 0.8}, temperature=1e-4)
        assert weights == pytest.approx({"a": 1.0, "b": 0.0})

    def test_large_temperature_tends_to_proportional(self) -> None:
        weights = softmax_weights({"a": 0.3, "b": 0.1}, temperature=1e6)
        assert weights["a"] / weights["b"] == pytest.approx(3.0, rel=1e-4)

    @pytest.mark.parametrize("temperature", [0.0, -1.0, math.inf, math.nan])
    def test_rejects_bad_temperature(self, temperature: float) -> None:
        with pytest.raises(ScoringError):
            softmax_weights({"a": 0.1}, temperature=temperature)


class TestRankWeights:
    def test_linear_shares(self) -> None:
        weights = rank_weights({"a": 0.3, "b": 0.2, "c": 0.1, "d": -0.5, "e": None})
        assert weights == pytest.approx({"a": 3 / 6, "b": 2 / 6, "c": 1 / 6, "d": 0.0, "e": 0.0})

    def test_ties_split_shares(self) -> None:
        weights = rank_weights({"a": 0.3, "b": 0.2, "c": 0.2, "d": 0.1})
        # Shares 4, (3 + 2) / 2 each, 1 over a total of 10.
        assert weights == pytest.approx({"a": 0.4, "b": 0.25, "c": 0.25, "d": 0.1})

    def test_ignores_margin(self) -> None:
        assert rank_weights({"a": 0.99, "b": 0.01}) == rank_weights({"a": 0.02, "b": 0.01})

    def test_nobody_positive(self) -> None:
        assert rank_weights({"a": 0.0, "b": -1.0}) == {"a": 0.0, "b": 0.0}


def test_softmax_weights_survive_a_skill_that_underflows() -> None:
    weights = softmax_weights({"a": 5e-324, "b": None}, temperature=2.0)
    assert weights == {"a": 1.0, "b": 0.0}
