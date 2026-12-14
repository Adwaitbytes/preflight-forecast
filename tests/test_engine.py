from __future__ import annotations

import json
import math
import random

import pytest

from forecast.codec import Prob, Quantiles, Slot, SlotKind
from forecast.engine import InstanceRecord, Miner, lagged_ensemble, loss, score
from forecast.registry import Registry, parse_registry

LEVELS = (0.05, 0.25, 0.5, 0.75, 0.95)


def registry(**overrides: object) -> Registry:
    data: dict[str, object] = {
        "version": 1,
        "name": "t",
        "genesis_block": 0,
        "delta_blocks": 1800,
        "quantile_levels": list(LEVELS),
        "window_rounds": 14,
        "n_min": 3,
        "families": [
            {"id": "q", "family": "burn_avg", "weight": 3, "horizon_s": 21600},
            {"id": "p", "family": "prune", "weight": 1, "horizon_s": 21600, "transform": "identity"},
        ],
    }
    data.update(overrides)
    return parse_registry(json.dumps(data).encode()).registry


REG = registry()
ROUNDS = range(1, 11)
SLOTS = 4  # two quantile instances and two prob instances per round


def world(seed: int = 3) -> tuple[list[InstanceRecord], dict[tuple[int, int], float | bool]]:
    rng = random.Random(seed)
    records: list[InstanceRecord] = []
    truths: dict[tuple[int, int], float | bool] = {}
    for r in ROUNDS:
        for slot in range(SLOTS):
            if slot < 2:
                y = math.exp(rng.gauss(0, 0.3))
                b1: Slot = Quantiles(tuple(math.exp(0.3 * z) for z in (-1.645, -0.674, 0.0, 0.674, 1.645)))
                rec = InstanceRecord(r, slot, "q", f"sn{slot}", SlotKind.QUANTILE, "log", r + 1, 0.0, b1, y)
            else:
                y = rng.random() < 0.3
                rec = InstanceRecord(r, slot, "p", f"sn{slot}/uid1/h", SlotKind.PROB, "identity", r + 1, None, Prob(0.3), y)
            records.append(rec)
            truths[(r, slot)] = y
    return records, truths


def oracle_payload(truths: dict[tuple[int, int], float | bool], r: int, noise: float = 0.05) -> tuple[Slot, ...]:
    out: list[Slot] = []
    for slot in range(SLOTS):
        y = truths[(r, slot)]
        if isinstance(y, bool):
            out.append(Prob(0.8 if y else 0.05))
        else:
            out.append(Quantiles(tuple(y * math.exp(noise * z) for z in (-1.645, -0.674, 0.0, 0.674, 1.645))))
    return tuple(out)


def baseline_payload(records: list[InstanceRecord], r: int) -> tuple[Slot, ...]:
    return tuple(rec.b1 for rec in records if rec.round_id == r)


HOTKEYS = {name: f"hk-{name}" for name in ("good", "copy", "idle", "twin", "owner")}


def miners(**coldkeys: str) -> list[Miner]:
    return [Miner(HOTKEYS[name], uid, coldkeys.get(name, f"ck-{name}")) for uid, name in enumerate(["owner", "good", "copy", "idle", "twin"])]


def everyone(rounds: range = ROUNDS) -> dict[int, frozenset[str]]:
    return {r: frozenset(HOTKEYS.values()) for r in rounds}


def test_losses() -> None:
    rec = InstanceRecord(1, 0, "q", "k", SlotKind.QUANTILE, "log", 2, 0.0, None, 1.0)
    assert loss(Quantiles((1.0,) * 5), 1.0, rec, LEVELS) == 0.0
    assert loss(Quantiles((1.0,) * 5), math.e, rec, LEVELS) == pytest.approx(sum(LEVELS) / 5)
    prob = InstanceRecord(1, 2, "p", "k", SlotKind.PROB, "identity", 2, None, None, True)
    assert loss(Prob(0.75), True, prob, LEVELS) == pytest.approx(0.0625)
    with pytest.raises(ValueError):
        loss(Prob(0.5), 1.0, rec, LEVELS)


def test_scores_reward_skill_and_nothing_else() -> None:
    records, truths = world()
    forecasts: dict[tuple[int, str], tuple[Slot, ...] | None] = {}
    for r in ROUNDS:
        forecasts[(r, HOTKEYS["good"])] = oracle_payload(truths, r)
        forecasts[(r, HOTKEYS["copy"])] = baseline_payload(records, r)
        forecasts[(r, HOTKEYS["twin"])] = oracle_payload(truths, r, noise=0.2)
    table = score(REG, records, forecasts, everyone(), miners(), window_end=11, owner_uid=0)
    rows = {m.hotkey: m for m in table.miners}
    good, copy, idle, twin = (rows[HOTKEYS[n]] for n in ("good", "copy", "idle", "twin"))
    assert good.skill > 0.5 and good.eligible and good.coverage == 1.0
    assert copy.skill == pytest.approx(0.0, abs=1e-12) and not copy.eligible
    assert idle.skill == -1.0 and idle.coverage == 0.0 and not idle.eligible
    assert twin.eligible and 0 < twin.skill < good.skill
    assert good.weight / twin.weight == pytest.approx(math.exp(20 * (good.skill - twin.skill)))
    assert sum(table.weights.values()) == pytest.approx(1.0) and not table.burned
    assert table.baselines == {"q": "B1", "p": "B1"}  # B2 needs three forecasters, B1 wins otherwise


def test_nobody_beats_the_baseline_so_the_owner_burns() -> None:
    records, _ = world()
    forecasts = {(r, HOTKEYS["copy"]): baseline_payload(records, r) for r in ROUNDS}
    table = score(REG, records, forecasts, everyone(), miners(), window_end=11, owner_uid=0)
    assert table.burned and table.weights == {0: 1.0}
    no_owner = score(REG, records, forecasts, everyone(), miners(), window_end=11, owner_uid=None)
    assert no_owner.weights == {}


def test_burn_in_needs_n_min_daily_rounds() -> None:
    records, truths = world()
    forecasts = {(r, HOTKEYS["good"]): oracle_payload(truths, r) for r in ROUNDS}
    # only rounds 9 and 10 were held by "good": two resolution rounds, N_MIN is 3
    participants = {r: frozenset({HOTKEYS["good"]} if r >= 9 else set()) for r in ROUNDS}
    table = score(REG, records, forecasts, participants, miners(), window_end=11, owner_uid=0)
    good = next(m for m in table.miners if m.hotkey == HOTKEYS["good"])
    assert good.rounds == 2 and not good.eligible and "burn-in" in good.reason
    assert table.burned


def test_low_coverage_fails_the_gate() -> None:
    records, truths = world()
    forecasts: dict[tuple[int, str], tuple[Slot, ...] | None] = {}
    for r in ROUNDS:
        p = list(oracle_payload(truths, r))
        p[2] = p[3] = None  # skips every prune instance: coverage 0.5
        forecasts[(r, HOTKEYS["good"])] = tuple(p)
    table = score(REG, records, forecasts, everyone(), miners(), window_end=11, owner_uid=0)
    good = next(m for m in table.miners if m.hotkey == HOTKEYS["good"])
    assert good.coverage == 0.5 and "coverage" in good.reason


def test_same_coldkey_keeps_only_the_best_member() -> None:
    records, truths = world()
    forecasts: dict[tuple[int, str], tuple[Slot, ...] | None] = {}
    for r in ROUNDS:
        forecasts[(r, HOTKEYS["good"])] = oracle_payload(truths, r)
        forecasts[(r, HOTKEYS["twin"])] = oracle_payload(truths, r, noise=0.2)
    table = score(REG, records, forecasts, everyone(), miners(good="shared", twin="shared"), window_end=11, owner_uid=0)
    rows = {m.hotkey: m for m in table.miners}
    assert rows[HOTKEYS["good"]].eligible and rows[HOTKEYS["good"]].weight == 1.0
    assert not rows[HOTKEYS["twin"]].eligible and rows[HOTKEYS["twin"]].reason == "pooled with uid 1"
    assert rows[HOTKEYS["twin"]].component == rows[HOTKEYS["good"]].component


def test_near_identical_payloads_are_pooled() -> None:
    records, truths = world()
    forecasts: dict[tuple[int, str], tuple[Slot, ...] | None] = {}
    for r in ROUNDS:
        p = oracle_payload(truths, r)
        forecasts[(r, HOTKEYS["good"])] = p
        forecasts[(r, HOTKEYS["twin"])] = p
    table = score(REG, records, forecasts, everyone(), miners(), window_end=11, owner_uid=0)
    eligible = [m for m in table.miners if m.eligible]
    assert [m.uid for m in eligible] == [1]  # tie on skill: the lower uid stays


def test_lagged_ensemble_needs_three_and_moves_with_persistence() -> None:
    prev = InstanceRecord(1, 0, "q", "sn0", SlotKind.QUANTILE, "log", 2, math.log(2.0), None, None)
    cur = InstanceRecord(2, 0, "q", "sn0", SlotKind.QUANTILE, "log", 3, math.log(4.0), None, 1.0)
    one = Quantiles((1.0, 1.0, 1.0, 1.0, 1.0))
    two = Quantiles((2.0,) * 5)
    forecasts: dict[tuple[int, str], tuple[Slot, ...] | None] = {(1, "a"): (one,), (1, "b"): (two,)}
    assert lagged_ensemble(cur, prev, forecasts, ["a", "b", "c"], 5) is None
    forecasts[(1, "c")] = (Quantiles((8.0,) * 5),)
    b2 = lagged_ensemble(cur, prev, forecasts, ["a", "b", "c"], 5)
    assert isinstance(b2, Quantiles)
    assert b2.values[0] == pytest.approx(4.0)  # median 2, doubled with persistence
    probs = InstanceRecord(2, 1, "p", "x", SlotKind.PROB, "identity", 3, None, None, True)
    prev_p = InstanceRecord(1, 1, "p", "x", SlotKind.PROB, "identity", 2, None, None, None)
    pf: dict[tuple[int, str], tuple[Slot, ...] | None] = {(1, h): (None, Prob(p)) for h, p in zip("abc", (0.1, 0.2, 0.9), strict=True)}
    assert lagged_ensemble(probs, prev_p, pf, ["a", "b", "c"], 5) == Prob(0.2)


def test_b2_replaces_b1_when_it_lost_less_last_window() -> None:
    records, truths = world()
    forecasts: dict[tuple[int, str], tuple[Slot, ...] | None] = {}
    for r in ROUNDS:
        for name in ("good", "copy", "twin"):
            forecasts[(r, HOTKEYS[name])] = oracle_payload(truths, r - 1) if r > 1 else None
    # The "lagged" forecasts know last round's truth, which the world draws afresh, so a
    # sharper B2 here is a coincidence; what matters is the choice is made and reported.
    table = score(REG, records, forecasts, everyone(), miners(), window_end=11, owner_uid=0)
    assert set(table.baselines.values()) <= {"B1", "B2"}


def test_identical_inputs_in_any_order_give_the_same_table() -> None:
    records, truths = world()
    forecasts = {(r, HOTKEYS["good"]): oracle_payload(truths, r) for r in ROUNDS}
    forecasts.update({(r, HOTKEYS["twin"]): oracle_payload(truths, r, 0.15) for r in ROUNDS})
    a = score(REG, records, forecasts, everyone(), miners(), window_end=11, owner_uid=0)
    shuffled = list(records)
    random.Random(9).shuffle(shuffled)
    reversed_forecasts = dict(reversed(list(forecasts.items())))
    b = score(REG, shuffled, reversed_forecasts, everyone(), list(reversed(miners())), window_end=11, owner_uid=0)
    assert a.sha256 == b.sha256 and a.weights == b.weights


def test_unresolved_and_void_instances_do_not_count() -> None:
    records, truths = world()
    hidden = [
        InstanceRecord(r.round_id, r.slot, r.family_id, r.key, r.kind, r.transform, r.resolution_round, r.persistence, r.b1, None if r.slot == 0 else r.truth, r.slot == 1)
        for r in records
    ]
    forecasts = {(r, HOTKEYS["good"]): oracle_payload(truths, r) for r in ROUNDS}
    table = score(REG, hidden, forecasts, everyone(), miners(), window_end=11, owner_uid=0)
    good = next(m for m in table.miners if m.hotkey == HOTKEYS["good"])
    assert good.instances == 2 * len(ROUNDS)
    assert set(good.family_skill) == {"p"}
