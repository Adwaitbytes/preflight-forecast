from __future__ import annotations

import json
import math
from statistics import median

import pytest

from forecast.codec import Prob, Quantiles, SlotKind
from forecast.registry import Registry, parse_registry
from forecast.source import RAO_PER_TAO, SubnetNeurons
from forecast.targets import (
    BurnAverage,
    PayPerSeat,
    Prune,
    TargetFamily,
    build_families,
    round_layout,
)
from forecast.targets.base import Instance

from .fakes import FnSource, neuron, neurons, subnet

HOST = 99


def registry(**overrides: object) -> Registry:
    data: dict[str, object] = {
        "version": 1,
        "name": "t",
        "genesis_block": 0,
        "delta_blocks": 1800,
        "quantile_levels": [0.05, 0.25, 0.5, 0.75, 0.95],
        "history_days": 2.0,
        "families": [
            {"id": "burn", "family": "burn_avg", "weight": 1, "horizon_s": 86400, "subnets": 2},
            {"id": "pay", "family": "pay_per_seat", "weight": 1, "horizon_s": 86400, "subnets": 2},
            {"id": "prune", "family": "prune", "weight": 1, "horizon_s": 86400, "transform": "identity", "subnets": 2, "per_subnet": 2},
        ],
    }
    data.update(overrides)
    return parse_registry(json.dumps(data).encode()).registry


REG = registry()
SUBNETS = {1: subnet(1, tao=300), 2: subnet(2, tao=200), 3: subnet(3, tao=100), HOST: subnet(HOST, tao=10**9)}


def family[T: TargetFamily](cls: type[T], index: int, reg: Registry = REG) -> T:
    return cls(reg.families[index], reg, frozenset({HOST}))


# --- burn_avg ---------------------------------------------------------------------------


def test_burn_instances_are_the_top_subnets_without_the_host() -> None:
    view = FnSource(subnets_fn=lambda b: SUBNETS)
    burn = family(BurnAverage, 0)
    assert [i.key for i in burn.instances(view, 10_000)] == ["sn1", "sn2"]


def test_burn_quantity_is_the_mean_of_24_samples_on_the_300_grid() -> None:
    view = FnSource(burn_fn=lambda n, b: b * RAO_PER_TAO)
    burn = family(BurnAverage, 0)
    inst = Instance("burn", "sn1", 1)
    y = burn.quantity(view, inst, 10_150)  # grid point 9,900
    assert y == pytest.approx(sum(9_900 - 300 * j for j in range(24)) / 24)
    sampled = sorted({b for kind, _, b in view.reads if kind == "burn"})
    assert len(sampled) == 24 and all(b % 300 == 0 for b in sampled)


def test_burn_quantity_is_none_when_any_sample_is_missing() -> None:
    view = FnSource(burn_fn=lambda n, b: None if b == 9_000 else RAO_PER_TAO)
    burn = family(BurnAverage, 0)
    assert burn.quantity(view, Instance("burn", "sn1", 1), 9_900) is None
    assert burn.quantity(view, Instance("burn", "sn1", 1), 1_000) is None  # history before block 0


def test_burn_b1_is_persistence_plus_historical_changes() -> None:
    # burn grows by a factor e every 7,200 blocks: every 1-day log change is exactly 1
    view = FnSource(burn_fn=lambda n, b: round(RAO_PER_TAO * math.exp(b / 7_200)))
    burn = family(BurnAverage, 0)
    inst = Instance("burn", "sn1", 1)
    cutoff = 72_000
    b1 = burn.reference(view, inst, cutoff)
    y_c = burn.quantity(view, inst, cutoff)
    assert isinstance(b1, Quantiles) and y_c is not None
    for v in b1.values:
        assert math.log(v) == pytest.approx(math.log(y_c) + 1.0, abs=1e-6)
    assert burn.persistence(view, inst, cutoff) == pytest.approx(math.log(y_c))
    changes = burn.history_changes(view, inst, cutoff)
    assert len(changes) == REG.history_blocks // REG.delta_blocks


def test_burn_without_state_has_no_baseline() -> None:
    burn = family(BurnAverage, 0)
    assert burn.reference(FnSource(), Instance("burn", "sn1", 1), 72_000) is None


def test_burn_manipulation_cost_and_admission() -> None:
    view = FnSource(burn_fn=lambda n, b: 2 * RAO_PER_TAO)
    burn = family(BurnAverage, 0)
    inst = Instance("burn", "sn1", 1)
    assert burn.manipulation_cost_tao(view, inst, 100) == 48.0
    assert burn.admit(view, inst, 100, 28)  # testnet: no emission, nothing to bound
    rich = registry(e_round_tao=1.0)
    costly = family(BurnAverage, 0, rich)
    gain = costly.gain_bound_tao(28)
    assert gain == pytest.approx(14 * 1.0 * 5.0 * (1 / 3) * (10.0 / 28))
    assert costly.admit(view, inst, 100, 28) == (3.0 * gain <= 48.0)
    assert not costly.admit(FnSource(), inst, 100, 28)  # unknown cost: dropped


# --- pay_per_seat -------------------------------------------------------------------------


def pay_world(emissions: list[float], price: float = 0.02) -> FnSource:
    rows = [neuron(0, "v", 9e9, permit=True)] + [neuron(i + 1, f"m{i}", e) for i, e in enumerate(emissions)]
    return FnSource(
        subnets_fn=lambda b: SUBNETS,
        neurons_fn=lambda n, b: neurons(n, b, rows, price=price),
        burn_fn=lambda n, b: RAO_PER_TAO,
    )


def test_pay_is_median_paid_miner_seat_in_tao_per_day() -> None:
    view = pay_world([0.0, 1e9, 3e9, 5e9])
    pay = family(PayPerSeat, 1)
    y = pay.quantity(view, Instance("pay", "sn1", 1), 500)
    assert y == pytest.approx(median([1e9, 3e9, 5e9]) / RAO_PER_TAO * 0.02 * (7_200 / 360))


def test_pay_is_void_without_paid_seats_or_price() -> None:
    pay = family(PayPerSeat, 1)
    assert pay.quantity(pay_world([0.0, 0.0]), Instance("pay", "sn1", 1), 500) is None
    assert pay.quantity(pay_world([1e9], price=0.0), Instance("pay", "sn1", 1), 500) is None
    assert pay.resolve(FnSource(), Instance("pay", "sn1", 1), 0, 500) is None


def test_pay_manipulation_cost_is_half_the_paid_seats() -> None:
    pay = family(PayPerSeat, 1)
    assert pay.manipulation_cost_tao(pay_world([1e9, 2e9, 3e9]), Instance("pay", "sn1", 1), 5) == 2.0


# --- prune ---------------------------------------------------------------------------------


def prune_world(replaced_at: int | None) -> FnSource:
    """Subnet 1: uid 1 (emission 1) and uid 2 (emission 2) are the weakest non-immune.
    uid 3 is immune at block 1,000. When `replaced_at` is set, uid 1 is re-registered then."""

    def rows(netuid: int, block: int) -> SubnetNeurons:
        if netuid != 1:
            return neurons(netuid, block, [neuron(0, f"x{netuid}", 5.0)])
        uid1 = neuron(1, "new", 0.5, registered=replaced_at) if replaced_at is not None and block >= replaced_at else neuron(1, "a", 1.0)
        return neurons(1, block, [neuron(0, "v", 9.0, permit=True), uid1, neuron(2, "b", 2.0), neuron(3, "c", 0.1, registered=950)])

    return FnSource(subnets_fn=lambda b: {1: subnet(1, tao=300), 2: subnet(2, tao=200, full=False)}, neurons_fn=rows, burn_fn=lambda n, b: 3 * RAO_PER_TAO)


def test_prune_instances_are_the_weakest_non_immune_uids_on_full_subnets() -> None:
    prune = family(Prune, 2)
    drawn = prune.instances(prune_world(None), 1_000)
    assert [(i.uid, i.hotkey, i.bucket) for i in drawn] == [(1, "a", 0), (2, "b", 1)]
    assert all(i.netuid == 1 for i in drawn)  # subnet 2 is not full


def churn_world() -> FnSource:
    """Four full subnets by pool TAO 1 > 2 > 3 > 4, plus the host. At block 10,000 subnet 1
    has no registration in the last day, 2 and 3 have one each, 4 has two (one of them
    a day and more ago, which does not count)."""
    registered = {1: [0, 0], 2: [0, 9_500], 3: [0, 9_000], 4: [9_990, 9_100, 2_000], HOST: [9_999, 9_999]}

    def rows(netuid: int, block: int) -> SubnetNeurons:
        return neurons(
            netuid, block, [neuron(uid, f"h{netuid}-{uid}", float(uid), registered=at) for uid, at in enumerate(registered[netuid])]
        )

    subnets = {n: subnet(n, tao=1_000 - n) for n in (1, 2, 3, 4)} | {HOST: subnet(HOST, tao=10**9)}
    return FnSource(subnets_fn=lambda b: subnets, neurons_fn=rows)


def churn_prune(**spec: object) -> Prune:
    fields: dict[str, object] = {
        "id": "prune", "family": "prune", "weight": 1, "horizon_s": 86400, "transform": "identity",
        "subnets": 2, "per_subnet": 1, "select": "churn", "candidates": 4,
    }
    reg = registry(families=[fields | spec])
    return family(Prune, 0, reg)


def test_churn_selection_ranks_by_recent_registrations_then_pool_tao() -> None:
    view = churn_world()
    assert churn_prune().subnets(view, 10_000) == [4, 2]  # 2 beats 3 on pool TAO
    assert churn_prune(subnets=5).subnets(view, 10_000) == [4, 2, 3]  # 1 has no churn
    assert churn_prune(candidates=2).subnets(view, 10_000) == [2]  # only the top 2 by pool
    assert churn_prune(churn_days=0.1).subnets(view, 10_000) == [2, 4]  # 720 blocks back: one each
    assert [i.netuid for i in churn_prune().instances(view, 10_000)] == [4, 2]


def test_pool_selection_is_the_default() -> None:
    prune = churn_prune(select="pool")
    assert prune.subnets(churn_world(), 10_000) == [1, 2]
    assert registry().families[2].select == "pool"


def test_prune_resolves_against_the_cutoff_holder() -> None:
    prune = family(Prune, 2)
    inst = prune.instances(prune_world(None), 1_000)[0]
    assert prune.resolve(prune_world(None), inst, 2_000, 9_000) is False
    assert prune.resolve(prune_world(5_000), inst, 2_000, 9_000) is True
    assert prune.resolve(prune_world(1_500), inst, 2_000, 9_000) is None  # gone before the cutoff
    assert prune.resolve(FnSource(), inst, 2_000, 9_000) is None


def test_prune_b1_is_the_smoothed_bucket_rate() -> None:
    prune = family(Prune, 2)
    view = prune_world(None)
    inst = prune.instances(view, 1_000)[0]
    b1 = prune.reference(view, inst, 40_000)
    origins = [40_000 - 7_200 - j * 1_800 for j in range(REG.history_blocks // 1_800)]
    n = sum(1 for o in origins if o >= 0)
    assert b1 == Prob(p=min(max(1 / (n + 2), 0.01), 0.99))
    assert prune.manipulation_cost_tao(view, inst, 1_000) == 3.0


def test_insider_registration_voids_an_instance() -> None:
    prune = family(Prune, 2)
    view = prune_world(5_000)
    inst = prune.instances(view, 1_000)[0]
    assert prune.void_at_resolve(view, inst, 2_000, 9_000, frozenset({"ck-new"}))
    assert not prune.void_at_resolve(view, inst, 2_000, 9_000, frozenset({"ck-someone"}))
    assert not prune.void_at_resolve(view, inst, 6_000, 9_000, frozenset({"ck-new"}))  # before the window
    assert not prune.void_at_resolve(view, inst, 2_000, 9_000, frozenset())


def test_insider_registration_after_the_open_voids_too() -> None:
    prune = family(Prune, 2)
    view = prune_world(1_500)  # registered between the open (1,000) and the cutoff (2,000)
    inst = prune.instances(prune_world(None), 1_000)[0]
    assert not prune.void_at_resolve(view, inst, 2_000, 9_000, frozenset({"ck-new"}))
    assert prune.void_at_resolve(view, inst, 2_000, 9_000, frozenset({"ck-new"}), since=1_000)


def test_an_insider_forecasting_its_own_uid_is_voided() -> None:
    prune = family(Prune, 2)
    view = prune_world(None)
    inst = prune.instances(view, 1_000)[0]
    assert inst.hotkey == "a"
    assert prune.void_at_resolve(view, inst, 2_000, 9_000, frozenset({"ck-a"}))
    assert not prune.void_at_resolve(view, inst, 2_000, 9_000, frozenset({"ck-b"}))


def test_one_forced_prune_settles_every_round_its_horizon_covers() -> None:
    weekly = registry(
        delta_blocks=7_200,
        e_round_tao=1.0,
        families=[{"id": "p7", "family": "prune", "weight": 1, "horizon_s": 604_800, "transform": "identity"}],
    )
    prune = Prune(weekly.families[0], weekly, frozenset({HOST}))
    assert prune.repeats == 7
    assert prune.gain_bound_tao(70) == pytest.approx(7 * 14 * 1.0 * (20.0 / 4) * (10.0 / 70))
    assert family(Prune, 2).repeats == 4  # 1-day horizon, 1,800-block rounds


# --- layout ---------------------------------------------------------------------------------


def test_round_layout_numbers_slots_in_registry_order() -> None:
    world = prune_world(None)
    view = FnSource(
        subnets_fn=world.subnets_fn,
        neurons_fn=world.neurons_fn,
        burn_fn=world.burn_fn,
    )
    families = build_families(REG, frozenset({HOST}))
    layout = round_layout(families, view, 1_000)
    assert [(item.slot, item.family.id) for item in layout] == [
        (0, "burn"), (1, "burn"), (2, "pay"), (3, "pay"), (4, "prune"), (5, "prune")
    ]
    assert [item.family.kind for item in layout][-1] is SlotKind.PROB


def test_round_layout_drops_instances_that_fail_the_bound() -> None:
    rich = registry(e_round_tao=1e6)
    view = prune_world(None)
    assert round_layout(build_families(rich, frozenset({HOST})), view, 1_000) == []


def test_prune_order_skips_the_owner_and_breaks_ties_by_incentive() -> None:
    from forecast.targets.prune import prune_order

    state = neurons(1, 1_000, [
        neuron(0, "owner", 0.0, owner=True),
        neuron(1, "a", 1.0, incentive=0.2),
        neuron(2, "b", 1.0, incentive=0.1),
        neuron(3, "young", 0.0, registered=950),
    ])
    assert [n.uid for n in prune_order(state, 1_000)] == [2, 1]


def test_prune_b1_waits_for_a_full_history() -> None:
    prune = family(Prune, 2)
    full = prune_world(None)
    inst = prune.instances(full, 1_000)[0]
    gappy = FnSource(
        subnets_fn=full.subnets_fn,
        neurons_fn=lambda n, b: None if 20_000 <= b < 22_000 else full.neurons_fn(n, b),
        burn_fn=full.burn_fn,
    )
    assert prune.reference(full, inst, 40_000) is not None
    assert family(Prune, 2).reference(gappy, inst, 40_000) is None
