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


@pytest.mark.parametrize("source_offset", [0, 9_500_000])
def test_lag_copy_can_only_reach_forecasts_two_rounds_old(source_offset: int) -> None:
    """The round comes from the host's head, never from the source block a strategy is
    handed: on testnet or a localnet replay those are different chains' numbers."""
    from forecast.miner import Miner, MinerConfig
    from forecast.sim.actors import Informed
    from forecast.sim.worlds import fake_hotkey
    from forecast.strategies import LagCopy
    from forecast.targets import build_families

    from .world import NETUID, network

    net = network()
    schedule = net.loaded.registry.schedule
    target = fake_hotkey("t-target")
    net.host.register(target, 2, "ck-target")
    source = Miner(
        MinerConfig(netuid=NETUID, hotkey=target, loaded=net.loaded),
        host=net.host, source=net.source, timelock=net.beacon,
        strategy=Informed(net.loaded.registry, seed=4), wallet=target,
    )
    copier = LagCopy(
        target,
        registry=net.loaded.registry,
        families=build_families(net.loaded.registry, frozenset({NETUID})),
        host=net.host,
        netuid=NETUID,
        timelock=net.beacon,
    )
    built = {}
    for r in (1, 2, 3):
        net.host.head_block = schedule.cutoff(r) - 20
        result = source.step()
        assert result is not None
        built[r] = {item.instance.key: slot for item, slot in zip(result.layout, result.slots, strict=True)}
    net.host.head_block = schedule.cutoff(3) - 20  # inside round 3: round 2 has not opened yet, round 1 has
    family = copier.families[0]
    instance = next(item.instance for item in result.layout if item.family.id == family.id)
    copied = copier.forecast(family, net.source, instance, net.host.head_block + source_offset)
    assert copier.source_round == 1
    sent = built[1][instance.key]
    if isinstance(sent, Quantiles):
        assert isinstance(copied, Quantiles) and copied.values == pytest.approx(sent.values, rel=1e-6)
    else:
        assert isinstance(sent, Prob) and isinstance(copied, Prob)
        assert copied.p == pytest.approx(sent.p, abs=1e-4)  # u16 on the wire
