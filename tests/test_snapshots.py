"""Validator-owned snapshots: a lite node plus the store resolves rounds with no archive,
two validators agree on every round hash, and a replay of the set recomputes it."""

from __future__ import annotations

import sqlite3
from collections.abc import Mapping
from pathlib import Path

import pytest

from forecast.host import round_field, sha256_field
from forecast.miner import Miner, MinerConfig
from forecast.recompute import recompute_round
from forecast.sim.actors import Informed
from forecast.sim.worlds import fake_hotkey
from forecast.snapshots import (
    SnapshotSet,
    SnapshotSource,
    Snapshotter,
    SourceBehind,
    StatePruned,
    grid_blocks,
)
from forecast.source import SourceView, SubnetNeurons, SubnetState
from forecast.store import Store
from forecast.strategies import Persistence, Strategy
from forecast.validator import Validator, ValidatorConfig, round_commitment

from .fakes import FnSource, neuron, neurons, subnet
from .world import NETUID, START, Net, network

LITE_STATE = 256


class LiteNode:
    """A lite node over a world: state for the last 256 blocks only. Any older read is a
    test failure, which proves the validator never needs an archive."""

    def __init__(self, inner: SourceView, keep: int = LITE_STATE) -> None:
        self.inner = inner
        self.keep = keep

    def _check(self, block: int) -> None:
        head = self.inner.head()
        if block > head or head - block > self.keep:
            raise AssertionError(f"lite node asked for block {block} at head {head}")

    def head(self) -> int:
        return self.inner.head()

    def timestamp(self, block: int) -> float:
        self._check(block)
        return self.inner.timestamp(block)

    def block_at_or_after(self, timestamp: float) -> int:
        raise AssertionError("a lite node has no time index; SnapshotSource searches its window")

    def subnets(self, block: int) -> Mapping[int, SubnetState] | None:
        self._check(block)
        return self.inner.subnets(block)

    def burn(self, netuid: int, block: int) -> int | None:
        self._check(block)
        return self.inner.burn(netuid, block)

    def neurons(self, netuid: int, block: int) -> SubnetNeurons | None:
        self._check(block)
        return self.inner.neurons(netuid, block)


# --- the snapshot set and source -------------------------------------------------------------


def fn_world(head: int) -> FnSource:
    return FnSource(
        subnets_fn=lambda block: {1: subnet(1, 5 * 10**12, burn=block), 2: subnet(2, 10**12)},
        neurons_fn=lambda netuid, block: neurons(netuid, block, [neuron(0, "a", 10.0), neuron(1, "b", 20.0)]),
        head_block=head,
    )


def test_snapshots_round_trip_exactly() -> None:
    live = fn_world(1_000)
    snapshots = SnapshotSet(sqlite3.connect(":memory:"))
    recording = SnapshotSource(live, snapshots, window=200)
    state, held = recording.subnets(900), recording.neurons(1, 950)
    replay = SnapshotSource(None, snapshots)
    assert replay.subnets(900) == state and replay.neurons(1, 950) == held
    assert replay.burn(1, 900) == 900 and replay.burn(7, 900) is None
    assert snapshots.count() == 2 and replay.head() == 950


def test_reads_outside_the_window_never_reach_the_node() -> None:
    live = fn_world(1_000)
    source = SnapshotSource(live, SnapshotSet(sqlite3.connect(":memory:")), window=200)
    assert source.neurons(1, 799) is None  # pruned on a lite node, and never recorded
    assert source.subnets(1_001) is None  # not produced yet
    assert ("neurons", 1, 799) not in live.reads and ("subnets", -1, 1_001) not in live.reads
    assert source.missed == 2
    with pytest.raises(StatePruned):
        source.timestamp(700)
    with pytest.raises(StatePruned):
        SnapshotSource(None, source.snapshots).block_at_or_after(12.0 * 900)


def test_block_times_are_found_inside_the_window_and_recorded() -> None:
    live = fn_world(1_000)
    snapshots = SnapshotSet(sqlite3.connect(":memory:"))
    source = SnapshotSource(live, snapshots, window=200)
    assert source.block_at_or_after(12.0 * 950 + 0.5) == 951
    assert SnapshotSource(None, snapshots).block_at_or_after(12.0 * 950 + 0.5) == 951
    with pytest.raises(SourceBehind):
        source.block_at_or_after(12.0 * 1_000 + 0.5)  # wait for the chain, never extrapolate
    with pytest.raises(StatePruned):
        source.block_at_or_after(12.0 * 500)


def test_grid_blocks() -> None:
    assert grid_blocks(0, 1_000, 300) == [0, 300, 600, 900]
    assert grid_blocks(301, 1_000, 300, offset=100) == [400, 700, 1_000]
    assert grid_blocks(-50, 10, 300) == [0]
    assert grid_blocks(10, 5, 300) == []


def test_audit_commitment_names_the_round_and_hash() -> None:
    info = round_commitment(17, "ab" * 32)
    assert sha256_field(info["fields"]) == "ab" * 32
    assert round_field(info["fields"]) == 17
    assert round_field([{"Raw3": "0xzz"}, {"Sha256": "0x00"}]) is None


# --- validators on a lite node ---------------------------------------------------------------


def lite_validator(net: Net, store: Store) -> Validator:
    source = SnapshotSource(LiteNode(net.source), store.snapshots, window=200)
    v = Validator(
        ValidatorConfig(netuid=NETUID, loaded=net.loaded, dry_run=True, weights_interval=1_800),
        host=net.host,
        source=source,
        timelock=net.beacon,
        store=store,
    )
    v.snapshotter = Snapshotter(source, v.families)
    return v


def archive_validator(net: Net) -> Validator:
    return Validator(
        ValidatorConfig(netuid=NETUID, loaded=net.loaded, dry_run=True, weights_interval=1_800),
        host=net.host,
        source=net.source,
        timelock=net.beacon,
        store=Store(":memory:"),
    )


def players(net: Net) -> list[Miner]:
    out: list[Miner] = []
    strategies: dict[str, Strategy] = {
        "informed": Informed(net.loaded.registry, seed=1),
        "persistence": Persistence(),
    }
    for uid, (name, strategy) in enumerate(strategies.items(), start=2):
        hotkey = fake_hotkey("s", name)
        net.host.register(hotkey, uid, fake_hotkey("s-ck", name))
        out.append(
            Miner(
                MinerConfig(netuid=NETUID, hotkey=hotkey, loaded=net.loaded),
                host=net.host, source=net.source, timelock=net.beacon, strategy=strategy, wallet=hotkey,
            )
        )
    return out


def drive(net: Net, validators: list[Validator], miners: list[Miner], last_round: int, tick: int = 150) -> None:
    """Step every validator once per `tick` blocks from the world's first block, with the
    miners committing 20 blocks before each cutoff, until every horizon has resolved."""
    schedule = net.loaded.registry.schedule
    commits = [schedule.cutoff(r) - 20 for r in range(1, last_round + 1)]
    horizon = max(net.loaded.registry.horizon_blocks(s) for s in net.loaded.registry.enabled)
    block = START
    while block <= schedule.cutoff(last_round) + horizon + 4 * tick:
        for moment in commits:
            if block - tick < moment <= block:
                net.host.head_block = moment
                for m in miners:
                    m.step()
        net.host.head_block = block
        for v in validators:
            v.step()
        block += tick


@pytest.fixture(scope="module")
def ran() -> tuple[Net, list[Validator], Validator]:
    net = network()
    lite = [lite_validator(net, Store(":memory:")), lite_validator(net, Store(":memory:"))]
    archive = archive_validator(net)
    drive(net, [*lite, archive], players(net), last_round=12)
    return net, lite, archive


def test_a_lite_node_and_snapshots_resolve_every_round(ran: tuple[Net, list[Validator], Validator]) -> None:
    _, (lite, _), _ = ran
    resolved = lite.store.db.execute(
        "SELECT COUNT(*), SUM(void) FROM instances WHERE resolved = 1"
    ).fetchone()
    assert resolved[0] > 100 and resolved[1] < resolved[0] / 4
    assert lite.store.snapshots.count() > 0
    assert len(lite.store.round_scores()) >= 12


def test_two_validators_with_separate_stores_agree_on_every_round_hash(
    ran: tuple[Net, list[Validator], Validator],
) -> None:
    _, (first, second), _ = ran
    hashes = first.store.round_scores()
    assert hashes and hashes == second.store.round_scores()
    assert first.store.db is not second.store.db


def test_snapshots_give_the_same_hashes_as_an_archive(ran: tuple[Net, list[Validator], Validator]) -> None:
    _, (lite, _), archive = ran
    assert [h for _, h, _ in lite.store.round_scores()] == [h for _, h, _ in archive.store.round_scores()]
    table = lite.store.round_score_table(12)
    assert table is not None and any(m["eligible"] for m in table["miners"])


def test_a_round_recomputes_from_host_data_and_the_snapshot_set(
    ran: tuple[Net, list[Validator], Validator],
) -> None:
    net, (lite, _), _ = ran
    first = lite.store.first_round()
    assert first is not None
    stored = dict((r, h) for r, h, _ in lite.store.round_scores())
    for round_id in (6, 12):
        again = recompute_round(
            net.loaded, NETUID, host=net.host, snapshots=lite.store.snapshots,
            timelock=net.beacon, round_id=round_id, first_round=first,
        )
        assert again.sha256 == stored[round_id]


def test_a_snapshot_file_loads_read_only(tmp_path: Path) -> None:
    path = tmp_path / "validator.sqlite"
    store = Store(path)
    SnapshotSource(fn_world(1_000), store.snapshots, window=200).neurons(1, 990)
    store.close()
    loaded = SnapshotSet.load(str(path))
    assert loaded.count() == 1 and SnapshotSource(None, loaded).neurons(1, 990) is not None
    loaded.put("ts", -1, 1, 12.0)  # the copy is writable; the file is untouched
    assert SnapshotSet.load(str(path)).count() == 1
