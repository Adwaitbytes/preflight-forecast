"""Scores, skill and weights. Pure functions over plain numbers, no chain and no I/O.

Every score here is a loss: lower is better and a perfect forecast scores zero. Skill turns
a loss into improvement over a baseline forecast, so targets with very different scales
(burn in rao, a probability) can be averaged per miner, and weights come from skill.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from itertools import pairwise

# Keeps the log score finite: a miner who says 0 and is wrong loses about 13.8, not infinity.
DEFAULT_EPS = 1e-6
# Twice the baseline's loss. Weighting already pays nothing below zero skill; the floor keeps
# one target's disaster from outweighing a miner's skill on every other target it averages with.
DEFAULT_SKILL_FLOOR = -1.0
_EXP_SAFE = 700.0  # math.exp overflows just above 709


class ScoringError(ValueError):
    pass


def check_quantiles(values: Sequence[float], levels: Sequence[float]) -> None:
    if not levels:
        raise ScoringError("at least one quantile level is needed")
    if len(values) != len(levels):
        raise ScoringError(f"{len(values)} values for {len(levels)} levels")
    if not all(math.isfinite(v) for v in values):
        raise ScoringError("quantile values must be finite")
    if not all(0.0 < level < 1.0 for level in levels):
        raise ScoringError("quantile levels must lie strictly between 0 and 1")
    if any(b <= a for a, b in pairwise(levels)):
        raise ScoringError("quantile levels must be strictly increasing")
    if any(b < a for a, b in pairwise(values)):
        raise ScoringError("quantile values must be non-decreasing")


def _clip(value: float, bounds: tuple[float, float] | None) -> float:
    if bounds is None:
        return value
    low, high = bounds
    return min(max(value, low), high)


def _check_bounds(bounds: tuple[float, float] | None) -> None:
    if bounds is not None and not bounds[0] < bounds[1]:
        raise ScoringError(f"bounds {bounds} must satisfy low < high")


def _pinball(value: float, level: float, observed: float) -> float:
    if observed >= value:
        return level * (observed - value)
    return (1.0 - level) * (value - observed)


def pinball_loss(
    values: Sequence[float],
    levels: Sequence[float],
    observed: float,
    *,
    bounds: tuple[float, float] | None = None,
) -> float:
    """Mean pinball loss across the quantile levels.

    `bounds` clips forecast and outcome into the target's physical range (a burn is never
    negative), which also caps what one absurd quantile can cost.
    """
    check_quantiles(values, levels)
    _check_bounds(bounds)
    if not math.isfinite(observed):
        raise ScoringError("the observed value must be finite")
    y = _clip(observed, bounds)
    losses = [_pinball(_clip(v, bounds), level, y) for v, level in zip(values, levels, strict=True)]
    return sum(losses) / len(losses)


def quantile_weights(levels: Sequence[float]) -> list[float]:
    """Each level's share of [0, 1], split at the midpoints between neighbouring levels.

    CRPS is twice the pinball loss integrated over every level, so a quantile set stands in
    for the integral with these widths. Uneven sets (0.05, 0.25, 0.5, ...) then weigh each
    level by the slice of the distribution it represents, not equally.
    """
    edges = [0.0, *((a + b) / 2 for a, b in pairwise(levels)), 1.0]
    return [high - low for low, high in pairwise(edges)]


def crps_from_quantiles(
    values: Sequence[float],
    levels: Sequence[float],
    observed: float,
    *,
    bounds: tuple[float, float] | None = None,
) -> float:
    """CRPS approximated from a quantile set. A positive weighting of pinball losses, so it
    stays a proper score: no forecast beats reporting the true quantiles in expectation."""
    check_quantiles(values, levels)
    _check_bounds(bounds)
    if not math.isfinite(observed):
        raise ScoringError("the observed value must be finite")
    y = _clip(observed, bounds)
    weights = quantile_weights(levels)
    return 2.0 * sum(
        w * _pinball(_clip(v, bounds), level, y)
        for v, level, w in zip(values, levels, weights, strict=True)
    )


def _check_probability(probability: float, eps: float) -> float:
    if not 0.0 < eps < 0.5:
        raise ScoringError(f"eps {eps} must lie in (0, 0.5)")
    if not 0.0 <= probability <= 1.0:
        raise ScoringError(f"probability {probability} is outside [0, 1]")
    return min(max(probability, eps), 1.0 - eps)


def brier_score(probability: float, outcome: bool, *, eps: float = DEFAULT_EPS) -> float:
    p = _check_probability(probability, eps)
    return (p - (1.0 if outcome else 0.0)) ** 2


def log_score(probability: float, outcome: bool, *, eps: float = DEFAULT_EPS) -> float:
    """Negative log likelihood of what happened."""
    p = _check_probability(probability, eps)
    return -math.log(p if outcome else 1.0 - p)


def skill_score(score: float, baseline: float, *, floor: float = DEFAULT_SKILL_FLOOR) -> float:
    """1 - score / baseline, floored. Positive means better than the baseline, 0 means equal.

    A zero baseline loss means the baseline was exactly right: matching it is parity, and
    any miss counts as the floor since no ratio exists to measure it.
    """
    if not (math.isfinite(score) and math.isfinite(baseline)) or score < 0 or baseline < 0:
        raise ScoringError(f"losses must be finite and non-negative, got {score} and {baseline}")
    if baseline == 0.0:
        return 0.0 if score == 0.0 else floor
    return max(1.0 - score / baseline, floor)


@dataclass(frozen=True)
class ResolvedScore:
    """One resolved forecast: the miner's loss and the baseline's loss on the same outcome,
    stamped with the block the outcome was read at."""

    block: int
    score: float
    baseline: float


@dataclass(frozen=True)
class RollingSkill:
    skill: float
    resolved: int
    effective: float  # sum of decay weights: how much recent evidence backs `skill`


def rolling_skill(
    history: Sequence[ResolvedScore],
    *,
    now_block: int,
    half_life_blocks: float,
    floor: float = DEFAULT_SKILL_FLOOR,
) -> RollingSkill:
    """Skill of the decayed loss sums: 1 - sum(w * score) / sum(w * baseline).

    A forecast resolved `half_life_blocks` ago counts half as much as one resolved now, so
    weight follows recent form. Losses are summed before dividing because a mean of
    per-forecast skills is not proper: a quiet outcome the baseline nearly hit makes
    1 - score / baseline plunge, and on synthetic data an honest forecaster with lower loss
    than the baseline still averaged negative skill. Feed one target per history, since
    losses on different scales would let the largest dominate the sums; average skills
    across targets instead.
    """
    if half_life_blocks <= 0:
        raise ScoringError("half_life_blocks must be positive")
    score_sum = 0.0
    baseline_sum = 0.0
    weight_sum = 0.0
    for item in history:
        if item.block > now_block:
            raise ScoringError(f"a score resolved at {item.block} is after now ({now_block})")
        if not (math.isfinite(item.score) and math.isfinite(item.baseline)):
            raise ScoringError("losses must be finite")
        if item.score < 0 or item.baseline < 0:
            raise ScoringError("losses must be non-negative")
        weight = 0.5 ** ((now_block - item.block) / half_life_blocks)
        score_sum += weight * item.score
        baseline_sum += weight * item.baseline
        weight_sum += weight
    # No history, or only history thousands of half-lives old: no evidence either way.
    if weight_sum == 0.0:
        return RollingSkill(skill=0.0, resolved=len(history), effective=0.0)
    skill = skill_score(score_sum, baseline_sum, floor=floor)
    return RollingSkill(skill=skill, resolved=len(history), effective=weight_sum)


class BurnIn(StrEnum):
    ZERO = "zero"  # no weight until the miner has a track record
    NEUTRAL = "neutral"  # counted at baseline parity (skill 0) until then


def apply_burn_in(
    skills: Mapping[str, RollingSkill], *, min_resolved: int, policy: BurnIn
) -> dict[str, float | None]:
    """Skill per hotkey after burn-in. None means the miner takes no part in weighting.

    A new hotkey with one lucky forecast would otherwise outrank miners with long records,
    and registering fresh hotkeys to fish for that luck would pay.
    """
    if min_resolved < 0:
        raise ScoringError("min_resolved must be non-negative")
    out: dict[str, float | None] = {}
    for hotkey, rolling in skills.items():
        if rolling.resolved >= min_resolved:
            out[hotkey] = rolling.skill
        else:
            out[hotkey] = None if policy is BurnIn.ZERO else 0.0
    return out


def _normalise(raw: Mapping[str, float]) -> dict[str, float]:
    total = sum(raw.values())
    if total <= 0.0:
        return dict.fromkeys(raw, 0.0)
    return {hotkey: value / total for hotkey, value in raw.items()}


def softmax_weights(skills: Mapping[str, float | None], *, temperature: float) -> dict[str, float]:
    """Weights proportional to exp(skill / T) - 1 over positive skill, zero elsewhere.

    The -1 makes weight rise from zero as skill rises from zero, so a miner copying the
    baseline (skill 0) earns nothing and one barely above it earns barely anything; a plain
    softmax over positive skill would pay a cliff of exp(0) the moment skill crossed zero.
    All zeros when nobody beats the baseline; the caller decides where emission goes then.
    """
    if not (math.isfinite(temperature) and temperature > 0):
        raise ScoringError("temperature must be positive and finite")
    scaled = {h: s / temperature for h, s in skills.items() if s is not None and s > 0}
    if not scaled:
        return dict.fromkeys(skills, 0.0)
    peak = max(scaled.values())
    raw = {h: 0.0 for h in skills}
    for hotkey, x in scaled.items():
        # expm1 keeps tiny skills from cancelling to zero. Past the point where exp would
        # overflow, the -1 is lost beside exp(peak) anyway, so shift by the peak instead.
        raw[hotkey] = math.expm1(x) if peak < _EXP_SAFE else math.exp(x - peak)
    if not any(raw.values()):
        # Every positive skill was too small to survive the division: split evenly
        # among the leaders rather than give nobody anything.
        best = max(s for s in skills.values() if s is not None)
        raw = {h: 1.0 if s == best else 0.0 for h, s in skills.items()}
    return _normalise(raw)


def rank_weights(skills: Mapping[str, float | None]) -> dict[str, float]:
    """Weights by rank among positive-skill miners: with n of them the best gets n shares,
    the next n - 1, down to 1. Tied miners split their ranks' shares evenly.

    Insensitive to how far ahead the leader is, so a miner cannot gain by taking extreme
    risks to post an outsized skill on a few lucky rounds.
    """
    positive = sorted(
        ((h, s) for h, s in skills.items() if s is not None and s > 0),
        key=lambda item: item[1],
        reverse=True,
    )
    raw = {h: 0.0 for h in skills}
    n = len(positive)
    i = 0
    while i < n:
        j = i
        while j + 1 < n and positive[j + 1][1] == positive[i][1]:
            j += 1
        shares = [float(n - rank) for rank in range(i, j + 1)]
        for hotkey, _ in positive[i : j + 1]:
            raw[hotkey] = sum(shares) / len(shares)
        i = j + 1
    return _normalise(raw)


# --- The mechanism's skill, gate and weights (MECHANISM.md section 4) ------------------


def empirical_quantile(data: Sequence[float], level: float) -> float:
    """Type-7 (linear interpolation) empirical quantile, in pure Python so every validator
    gets the same double (section 4.2). Sorts its own copy."""
    if not data:
        raise ScoringError("no data to take a quantile of")
    if not 0.0 <= level <= 1.0:
        raise ScoringError(f"level {level} is outside [0, 1]")
    ordered = sorted(data)
    h = (len(ordered) - 1) * level
    low = math.floor(h)
    high = min(low + 1, len(ordered) - 1)
    return ordered[low] + (h - low) * (ordered[high] - ordered[low])


def ratio_skill(miner_loss: float, baseline_loss: float, *, eps: float) -> float:
    """SS = clip(1 - sum L_i / max(sum L_b, eps), -1, 1), from loss sums (section 4.3).

    Summing before dividing keeps one near-perfect baseline instance from blowing the
    score up, and for a fixed baseline the score is a positive affine map of the miner's
    loss, so honest reporting stays optimal."""
    if not (math.isfinite(miner_loss) and math.isfinite(baseline_loss)):
        raise ScoringError("loss sums must be finite")
    if miner_loss < 0 or baseline_loss < 0:
        raise ScoringError("loss sums must be non-negative")
    if eps <= 0:
        raise ScoringError("eps must be positive")
    return min(max(1.0 - miner_loss / max(baseline_loss, eps), -1.0), 1.0)


def standard_error(per_round: Sequence[float]) -> float:
    """stdev_r(s_r) / sqrt(#rounds); infinite with fewer than two rounds, so a miner with a
    single round can never clear the significance gate."""
    n = len(per_round)
    if n < 2:
        return math.inf
    mean = math.fsum(per_round) / n
    variance = math.fsum((s - mean) ** 2 for s in per_round) / (n - 1)
    return math.sqrt(variance) / math.sqrt(n)


def softmax_eligible(skills: Mapping[int, float], *, beta: float) -> dict[int, float]:
    """w_i = exp(BETA (S_i - max S)) / sum_j exp(BETA (S_j - max S)) over the eligible set
    (section 4.8). Summed in uid order, so the doubles do not depend on dict order."""
    if not (math.isfinite(beta) and beta > 0):
        raise ScoringError("beta must be positive and finite")
    if not skills:
        return {}
    if not all(math.isfinite(s) for s in skills.values()):
        raise ScoringError("skills must be finite")
    uids = sorted(skills)
    peak = max(skills[u] for u in uids)
    raw = [math.exp(beta * (skills[u] - peak)) for u in uids]
    total = math.fsum(raw)
    return {u: r / total for u, r in zip(uids, raw, strict=True)}
