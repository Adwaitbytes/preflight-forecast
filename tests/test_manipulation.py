"""Section 5.9: the marginal gain bound, the rank-aware forcing cost, the drand-drawn
scoring subset, and the stores filed before it."""

from __future__ import annotations

import json
import math
import sqlite3
from pathlib import Path

import pytest

from forecast.engine import scoring_subset
from forecast.recompute import recompute_round
from forecast.registry import load_registry, parse_registry
from forecast.source import RAO_PER_TAO
from forecast.store import Store
from forecast.targets import Prune
from forecast.targets.base import Instance
from forecast.targets.prune import BURN_INCREASE

from .fakes import FnSource
from .test_snapshots import drive, lite_validator, players
from .world import NETUID, network


def prune_family(**family: object) -> Prune:
    spec: dict[str, object] = {"id": "p", "family": "prune", "weight": 1, "horizon_s": 86_400, "transform": "identity"}
    spec.update(family)
    raw = json.dumps(
        {
            "version": 1, "name": "t", "genesis_block": 0, "delta_blocks": 7_200,
            "quantile_levels": [0.5], "window_rounds": 7, "beta": 15.0, "e_round_tao": 10.0,
            "families": [spec],
        }
    ).encode()
    registry = parse_registry(raw).registry
    return Prune(registry.families[0], registry, frozenset())


def test_the_marginal_gain_is_one_minus_q_squared_over_the_baseline_loss() -> None:
    marginal = prune_family(baseline_loss=0.0334)
    worst = prune_family()
    n = 7 * 80
    # repeats 1 (1-day horizon, daily rounds), W 7, E 10, slope BETA / 4, omega 1
    assert marginal.gain_bound_tao(n, 0.2) == pytest.approx(7 * 10.0 * 3.75 * (1 - 0.04) / (n * 0.0334))
    assert marginal.gain_bound_tao(n, None) == marginal.gain_bound_tao(n, 0.5)
    assert marginal.gain_bound_tao(n, 0.99) < marginal.gain_bound_tao(n, 0.5)
    assert worst.gain_bound_tao(n) == pytest.approx(7 * 10.0 * 3.75 * 10.0 / n)


def test_forcing_rank_k_costs_k_plus_one_escalating_burns() -> None:
    prune = prune_family()
    view = FnSource(burn_fn=lambda n, b: RAO_PER_TAO // 2)
    cost = [prune.manipulation_cost_tao(view, Instance("p", "k", 1, uid=1, hotkey="h", bucket=k), 10) for k in (0, 3)]
    assert cost[0] == pytest.approx(0.5)
    assert cost[1] == pytest.approx(0.5 * sum(BURN_INCREASE**i for i in range(4)))
    assert prune.manipulation_cost_tao(FnSource(), Instance("p", "k", 1, bucket=0), 10) is None


def test_the_scoring_subset_is_seeded_and_sized() -> None:
    slots = list(range(40))
    a = scoring_subset(b"\x01" * 32, 7, "prune_7d", slots, 0.25)
    assert len(a) == 10 and a <= set(slots)
    assert a == scoring_subset(b"\x01" * 32, 7, "prune_7d", list(reversed(slots)), 0.25)
    assert a != scoring_subset(b"\x02" * 32, 7, "prune_7d", slots, 0.25)
    assert scoring_subset(b"", 7, "x", slots, 1.0) == frozenset(slots)
    assert len(scoring_subset(b"\x03", 1, "x", [5], 0.1)) == 1


def test_a_subset_scored_round_is_identical_on_two_validators_and_a_replay() -> None:
    net = network(score_share=0.5)
    lite = [lite_validator(net, Store(":memory:")), lite_validator(net, Store(":memory:"))]
    drive(net, lite, players(net), last_round=8)
    first, second = lite
    rows = first.store.db.execute(
        "SELECT round_id, family_id, COUNT(*), SUM(scored) FROM instances WHERE resolved = 1 GROUP BY 1, 2"
    ).fetchall()
    assert rows and all(scored == math.ceil(total / 2) for _, _, total, scored in rows)
    assert first.store.round_scores() == second.store.round_scores()
    stored = dict((r, h) for r, h, _ in first.store.round_scores())
    again = recompute_round(
        net.loaded, NETUID, host=net.host, snapshots=first.store.snapshots,
        timelock=net.beacon, round_id=8, first_round=first.store.first_round() or 1,
    )
    assert again.sha256 == stored[8]


def test_a_store_filed_before_subsets_gains_the_column(tmp_path: Path) -> None:
    path = tmp_path / "old.sqlite"
    db = sqlite3.connect(path)
    db.execute(
        "CREATE TABLE instances (round_id INTEGER NOT NULL, slot INTEGER NOT NULL, family_id TEXT NOT NULL,"
        " key TEXT NOT NULL, kind TEXT NOT NULL, transform TEXT NOT NULL, resolution_round INTEGER NOT NULL,"
        " resolve_block INTEGER NOT NULL, persistence REAL, b1 TEXT, instance TEXT NOT NULL, truth TEXT,"
        " void INTEGER NOT NULL DEFAULT 0, resolved INTEGER NOT NULL DEFAULT 0, PRIMARY KEY (round_id, slot))"
    )
    db.execute("INSERT INTO instances (round_id, slot, family_id, key, kind, transform, resolution_round,"
               " resolve_block, b1, instance) VALUES (1, 0, 'p', 'k', 'prob', 'identity', 2, 9, 'null', '{}')")
    db.commit()
    db.close()
    records = Store(path).records()
    assert len(records) == 1 and records[0].scored


def test_a_forced_seat_changes_hands_from_the_forcing_block_and_can_be_forced_again() -> None:
    from forecast.sim.forcer import ForcedSource

    from .fakes import neuron, neurons

    world = ForcedSource(FnSource(neurons_fn=lambda n, b: neurons(n, b, [neuron(0, "v", 1.0), neuron(1, "a", 2.0)])))
    assert world.force(1, 1, "a", 100) and not world.force(1, 1, "a", 200)
    before, after = world.neurons(1, 99), world.neurons(1, 100)
    assert before is not None and after is not None
    held = before.holder(1)
    assert held is not None and held.hotkey == "a"
    first = after.holder(1)
    assert first is not None and first.hotkey != "a" and first.block_at_registration == 100
    assert world.force(1, 1, first.hotkey, 300)
    again = world.neurons(1, 300)
    third = None if again is None else again.holder(1)
    assert third is not None and third.hotkey not in ("a", first.hotkey)


def test_admission_drops_the_same_instances_on_two_validators_and_a_replay() -> None:
    # At this emission the synthetic world's cheapest prune instances fail A3 and the rest pass.
    net = network(e_round_tao=0.001)
    lite = [lite_validator(net, Store(":memory:")), lite_validator(net, Store(":memory:"))]
    drive(net, lite, players(net), last_round=8)
    first, second = lite
    free = network()
    everyone = lite_validator(free, Store(":memory:"))
    drive(free, [everyone], players(free), last_round=8)

    def filed(store: Store) -> dict[str, int]:
        return dict(store.db.execute("SELECT family_id, COUNT(*) FROM instances GROUP BY 1").fetchall())

    assert 0 < filed(first.store)["prune_1d"] < filed(everyone.store)["prune_1d"]
    assert first.store.round_scores() == second.store.round_scores()
    stored = dict((r, h) for r, h, _ in first.store.round_scores())
    again = recompute_round(
        net.loaded, NETUID, host=net.host, snapshots=first.store.snapshots,
        timelock=net.beacon, round_id=8, first_round=first.store.first_round() or 1,
    )
    assert again.sha256 == stored[8]


@pytest.mark.parametrize(("name", "e_round"), [("v1.json", 1.0), ("testnet.json", 0.0)])
def test_the_shipped_registries_size_the_prune_gain_from_the_backtest(name: str, e_round: float) -> None:
    registry = load_registry(Path(__file__).resolve().parent.parent / "registry" / name).registry
    assert registry.e_round_tao == e_round and registry.kappa == 3.0 and registry.score_share == 1.0
    losses = {f.id: f.baseline_loss for f in registry.families if f.family == "prune"}
    assert losses == {"prune_7d": 0.1313, "prune_1d": 0.0334}
