from __future__ import annotations

import pytest

from forecast.admission import RawCommitment
from forecast.host import sha256_field
from forecast.miner import Miner, MinerConfig
from forecast.sim.actors import Informed
from forecast.sim.worlds import fake_hotkey
from forecast.store import Store
from forecast.strategies import Persistence, Strategy
from forecast.validator import SPEC_VERSION, Validator, ValidatorConfig, format_table

from .world import NETUID, Net, network


def validator(net: Net, store: Store | None = None, *, dry_run: bool = False) -> Validator:
    return Validator(
        ValidatorConfig(netuid=NETUID, loaded=net.loaded, dry_run=dry_run, weights_interval=1_800, commit_score_hash=True),
        host=net.host,
        source=net.source,
        timelock=net.beacon,
        store=store or Store(":memory:"),
        wallet=None if dry_run else net.validator,
    )


def miners(net: Net) -> dict[str, Miner]:
    out: dict[str, Miner] = {}
    strategies: dict[str, Strategy] = {
        "informed": Informed(net.loaded.registry, seed=1),
        "persistence": Persistence(),
    }
    for uid, (name, strategy) in enumerate(strategies.items(), start=2):
        hotkey = fake_hotkey("t", name)
        net.host.register(hotkey, uid, fake_hotkey("t-ck", name))
        out[name] = Miner(
            MinerConfig(netuid=NETUID, hotkey=hotkey, loaded=net.loaded),
            host=net.host, source=net.source, timelock=net.beacon, strategy=strategy, wallet=hotkey,
        )
    return out


def play(net: Net, v: Validator, rounds: range, players: dict[str, Miner]) -> None:
    schedule = net.loaded.registry.schedule
    for r in rounds:
        net.host.head_block = schedule.cutoff(r) - 20
        for m in players.values():
            m.step()
        net.host.head_block = schedule.cutoff(r) + 40
        v.step()


def test_full_cycle_pays_the_informed_miner_and_sets_versioned_weights() -> None:
    net = network()
    net.host.published.append(RawCommitment(net.owner, 1, ({"Sha256": "0x" + net.loaded.hex},)))
    v = validator(net)
    assert v.check_registry(net.host.head_block) is None
    players = miners(net)
    play(net, v, range(1, 17), players)
    report = v.step()
    assert report.table is not None
    rows = {m.uid: m for m in report.table.miners}
    assert rows[2].eligible and rows[2].weight == 1.0, format_table(report.table)
    assert not rows[3].eligible and rows[3].skill == pytest.approx(0.0, abs=0.05)
    assert net.host.weights, "weights were set through the host"
    block, weights, version = net.host.weights[-1]
    assert weights == {2: 1.0} and version == SPEC_VERSION
    del block
    audits = [c for c in net.host.published if c.hotkey == net.validator]
    assert audits and sha256_field(audits[-1].fields) is not None


def test_dry_run_computes_but_sets_nothing() -> None:
    net = network()
    v = validator(net, dry_run=True)
    play(net, v, range(1, 6), miners(net))
    assert net.host.weights == []
    assert all(c.hotkey != net.validator for c in net.host.published)
    assert v.store.db.execute("SELECT COUNT(*) FROM weights_log WHERE submitted = 0").fetchone()[0] > 0


def test_without_skill_the_owner_gets_the_weight() -> None:
    net = network()
    v = validator(net)
    players = {"persistence": miners(net)["persistence"]}
    play(net, v, range(1, 14), players)
    assert net.host.weights[-1][1] == {0: 1.0}


def test_registry_problems_are_reported() -> None:
    net = network()
    v = validator(net, dry_run=True)
    assert v.check_registry(net.host.head_block) == "the owner has not published a registry hash on chain"
    net.host.published.append(RawCommitment(net.owner, 1, ({"Sha256": "0x" + "00" * 32},)))
    problem = v.check_registry(net.host.head_block)
    assert problem is not None and problem.startswith("registry mismatch")


def test_a_restarted_validator_resumes_and_a_fresh_one_agrees() -> None:
    # A short window, so a fresh validator's default backfill covers far fewer rounds
    # than the long-running one has filed: it must still reach the same table.
    net = network(window_rounds=4)
    store = Store(":memory:")
    v = validator(net, store)
    play(net, v, range(1, 17), miners(net))
    resumed = validator(net, store)
    assert resumed.rounds_to_file(net.host.finalized()) == []
    first = v.step().table
    fresh = Validator(
        ValidatorConfig(netuid=NETUID, loaded=net.loaded, dry_run=True),
        host=net.host, source=net.source, timelock=net.beacon, store=Store(":memory:"),
    )
    assert len(fresh.rounds_to_file(net.host.finalized())) < 16
    again = fresh.step().table
    assert first is not None and again is not None
    assert any(m.eligible for m in first.miners)
    assert first.sha256 == again.sha256


def test_a_store_from_another_registry_is_refused() -> None:
    net = network()
    store = Store(":memory:")
    validator(net, store)
    other = network(window_rounds=7)
    with pytest.raises(ValueError):
        validator(other, store)
