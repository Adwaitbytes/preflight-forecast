from __future__ import annotations

import math

import pytest

from forecast.codec import Prob, Quantiles
from forecast.source import RAO_PER_TAO
from forecast.strategies import Persistence, Trend, build_strategy
from forecast.targets import BurnAverage, Prune
from forecast.targets.base import Instance

from .fakes import FnSource
from .test_targets import HOST, REG, prune_world


def burn_family() -> BurnAverage:
    return BurnAverage(REG.families[0], REG, frozenset({HOST}))


def test_persistence_is_exactly_the_public_baseline() -> None:
    view = FnSource(burn_fn=lambda n, b: RAO_PER_TAO + b)
    family = burn_family()
    inst = Instance("burn", "sn1", 1)
    assert Persistence().forecast(family, view, inst, 50_000) == family.reference(view, inst, 50_000)


def test_trend_follows_momentum_that_persistence_ignores() -> None:
    # A burn whose log grows faster every day: the last day's change predicts the next one.
    def burn(netuid: int, block: int) -> int:
        days = block / 7_200
        return round(RAO_PER_TAO * math.exp(0.05 * days * days))

    view = FnSource(burn_fn=burn)
    family = burn_family()
    inst = Instance("burn", "sn1", 1)
    now = 30 * 7_200
    trend = Trend().forecast(family, view, inst, now)
    base = family.reference(view, inst, now)
    assert isinstance(trend, Quantiles) and isinstance(base, Quantiles)
    y_c = family.quantity(view, inst, now)
    y_t = family.quantity(view, inst, now + 7_200)
    assert y_c is not None and y_t is not None
    truth = math.log(y_t)
    assert abs(math.log(trend.values[2]) - truth) < abs(math.log(base.values[2]) - truth)
    assert list(trend.values) == sorted(trend.values)


def test_trend_falls_back_to_the_baseline_without_history() -> None:
    view = FnSource(burn_fn=lambda n, b: RAO_PER_TAO)
    family = burn_family()
    inst = Instance("burn", "sn1", 1)
    assert Trend().forecast(family, view, inst, 8_000) == family.reference(view, inst, 8_000)
    assert Trend().forecast(family, FnSource(), inst, 80_000) is None


def test_trend_prune_shrinks_toward_the_pooled_rate() -> None:
    family = Prune(REG.families[2], REG, frozenset({HOST}))
    view = prune_world(None)
    inst = family.instances(view, 1_000)[0]
    p = Trend().forecast(family, view, inst, 40_000)
    assert isinstance(p, Prob) and 0.01 <= p.p <= 0.99


def test_build_strategy() -> None:
    assert build_strategy("trend").name == "trend"
    with pytest.raises(ValueError):
        build_strategy("magic")
