"""A flaky connection or a sleeping host: a missed open, a missed resolve block, a weight
set whose connection drops mid-commit. Miners still commit the validators' exact instance
set, validators still file and resolve every round, and weights are never sent twice."""

from __future__ import annotations

import sqlite3
from collections.abc import Mapping, Sequence
from typing import Any

import pytest

from forecast.cli import STALLED_EXIT, Watchdog
from forecast.host import Submitted
from forecast.miner import STRATEGY, Miner
from forecast.snapshots import SnapshotSet, SnapshotSource, Snapshotter, grid_blocks
from forecast.source import SourceView, SubnetState, connection_lost
from forecast.store import Store
from forecast.strategies import Trend
from forecast.targets import build_families, round_layout
from forecast.targets.base import SNAPSHOT_GRID
from forecast.validator import Validator, ValidatorConfig

from .fakes import FnSource, LiteNode, PruningNode, subnet
from .test_miner_lite import lite_miner
from .test_snapshots import archive_validator, players
from .world import NETUID, START, Net, network

REACH = 7_200


def reaching_source(node: SourceView) -> SnapshotSource:
    return SnapshotSource(
        node, SnapshotSet(sqlite3.connect(":memory:")), window=200, tolerance=SNAPSHOT_GRID, reach=REACH
    )


def keys(layout: Sequence[Any]) -> list[str]:
    return [item.instance.key for item in layout]


# --- the source: reads past the window --------------------------------------------------------


class Dropping(FnSource):
    """A node whose connection drops on the next `drops` reads."""

    drops: int = 0

    def subnets(self, block: int) -> Mapping[int, SubnetState] | None:
        if self.drops:
            self.drops -= 1
            raise ConnectionError("Connection to wss://entrypoint-finney lost")
        return super().subnets(block)


def test_a_dropped_connection_is_never_recorded_as_missing_state() -> None:
    live = Dropping(subnets_fn=lambda block: {1: subnet(1, 10**12)}, head_block=1_000)
    live.drops = 1
    source = SnapshotSource(live, SnapshotSet(sqlite3.connect(":memory:")), window=200, reach=2_000)
    with pytest.raises(ConnectionError):
        source.subnets(500)  # past the window: asked of the node, which drops
    assert source.missed == 0 and source.snapshots.count() == 0
    assert source.subnets(500) is not None  # the retry after the reconnect reads it exactly
    assert source.deep_reads == 1 and source.snapshots.count() == 1


def test_state_the_node_no_longer_holds_counts_as_missing() -> None:
    live = FnSource(subnets_fn=lambda block: {}, head_block=1_000)  # pruned: an empty map
    source = SnapshotSource(live, SnapshotSet(sqlite3.connect(":memory:")), window=200, reach=2_000)
    assert source.subnets(500) is None and source.snapshots.count() == 0
    assert source.subnets(-1_500) is None  # beyond reach: the node is never asked
    assert ("subnets", -1, -1_500) not in live.reads


def test_the_sdk_transport_errors_are_connection_losses() -> None:
    class RpcConnectionError(Exception):
        pass

    class RpcPolicyError(RpcConnectionError):
        pass

    assert connection_lost(RpcPolicyError("429")) and connection_lost(TimeoutError())
    assert not connection_lost(RuntimeError("State already discarded"))


def test_the_snapshotter_backfills_points_missed_while_offline() -> None:
    class Grid:
        def snapshot_blocks(self, low: int, high: int) -> list[int]:
            return grid_blocks(low, high, 300)

        def record(self, view: SourceView, block: int) -> None:
            view.subnets(block)

    live = FnSource(subnets_fn=lambda block: {1: subnet(1, 10**12, burn=block)}, head_block=5_000)
    source = SnapshotSource(live, SnapshotSet(sqlite3.connect(":memory:")), window=200, reach=3_000)
    snapshotter = Snapshotter(source, [Grid()], backfill_per_step=2)
    missed = grid_blocks(2_000, 5_000, 300)
    assert snapshotter.step(backfill=False) == 1  # only the point inside the window
    assert snapshotter.step() == 2  # then the two newest older ones
    for _ in range(4):
        snapshotter.step()
    assert all(source.snapshots.point_done(b) for b in missed)
    assert SnapshotSource(None, source.snapshots).burn(1, missed[0]) == missed[0]


# --- the miner: a missed open ------------------------------------------------------------------


def test_a_miner_that_slept_through_the_open_reads_it_exactly_and_commits() -> None:
    net = network()
    source = reaching_source(LiteNode(net.source, keep=10**9))
    m = lite_miner(net, source, Trend())
    schedule = net.loaded.registry.schedule
    net.host.head_block = schedule.cutoff(2) - 20  # 1,780 blocks past the open: far out of the window
    built = m.step()
    assert built is not None and not built.approximate and m.state.committed_round == 2
    expected = round_layout(build_families(net.loaded.registry, frozenset({NETUID})), net.source, schedule.open(2))
    assert keys(built.layout) == keys(expected)  # the validators' exact instance set
    assert source.deep_reads > 0


def test_an_unreadable_open_is_asked_again_then_built_from_state_near_it() -> None:
    net = network()
    source = reaching_source(PruningNode(net.source))
    m = lite_miner(net, source, Trend())
    schedule = net.loaded.registry.schedule
    near = schedule.open(2) - 30
    net.host.head_block = near  # the recorder read state here, then the host slept
    with source.exact():
        round_layout(m.families, source, near)
    net.host.head_block = schedule.cutoff(2) - 20
    assert m.step() is None and m.state.committed_round is None  # still asking for the exact open
    net.host.head_block = schedule.cutoff(2) - 10  # the last chance
    built = m.step()
    assert built is not None and built.approximate and m.state.committed_round == 2
    assert keys(built.layout) == keys(round_layout(m.families, net.source, near))
    counts = built.counts()
    assert counts[STRATEGY] == 0  # B1 in every slot it can build
    assert any(c.hotkey == m.config.hotkey for c in net.host.published)


def test_with_no_state_near_the_open_the_round_is_skipped_not_committed_wrong() -> None:
    net = network()
    m = lite_miner(net, reaching_source(PruningNode(net.source)), Trend())
    net.host.head_block = net.loaded.registry.schedule.cutoff(2) - 10
    assert m.step() is None and m.state.committed_round is None
    assert not net.host.published


# --- the validator: missed opens and resolve blocks ---------------------------------------------


def reaching_validator(net: Net) -> Validator:
    store = Store(":memory:")
    source = SnapshotSource(LiteNode(net.source, keep=10**9), store.snapshots, window=200, reach=REACH)
    v = Validator(
        ValidatorConfig(netuid=NETUID, loaded=net.loaded, dry_run=True, weights_interval=1_800),
        host=net.host,
        source=source,
        timelock=net.beacon,
        store=store,
    )
    v.snapshotter = Snapshotter(source, v.families)
    return v


def test_a_validator_that_slept_through_opens_and_resolves_files_the_same_rounds() -> None:
    net = network()
    sleepy, archive = reaching_validator(net), archive_validator(net)
    miners: list[Miner] = players(net)
    schedule = net.loaded.registry.schedule
    asleep = range(schedule.cutoff(3) - 100, schedule.cutoff(6) + 200)  # opens of 4 to 7, resolves of 1 to 3
    last_round, tick = 8, 150
    commits = [schedule.cutoff(r) - 20 for r in range(1, last_round + 1)]
    horizon = max(net.loaded.registry.horizon_blocks(s) for s in net.loaded.registry.enabled)
    block = START
    while block <= schedule.cutoff(last_round) + horizon + 4 * tick:
        for moment in commits:
            if block - tick < moment <= block:
                net.host.head_block = moment
                for miner in miners:
                    miner.step()
        net.host.head_block = block
        archive.step()
        if block not in asleep:
            sleepy.step()
        block += tick
    filed = sleepy.store.db.execute(
        "SELECT round_id, COUNT(*), SUM(void) FROM instances WHERE resolved = 1 GROUP BY round_id"
    ).fetchall()
    assert {r for r, _, _ in filed} >= set(range(1, 7))  # every round slept through still has instances
    assert sleepy.store.round_scores() == archive.store.round_scores()


# --- weights: a reconnect mid-commit -------------------------------------------------------------


DROPPED = "Connection lost while waiting for a subscription response (e.g. extrinsic finalization)."


def weights_validator(net: Net, sleeps: list[float]) -> Validator:
    return Validator(
        ValidatorConfig(
            netuid=NETUID,
            loaded=net.loaded,
            weights_interval=1_800,
            hotkey=net.validator,
            weights_retry_s=(1.0, 2.0),
        ),
        host=net.host,
        source=net.source,
        timelock=net.beacon,
        store=Store(":memory:"),
        wallet=net.validator,
        sleep=sleeps.append,
    )


def test_a_weight_set_that_landed_before_the_connection_dropped_is_not_sent_again(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    net = network()
    real = net.host.set_weights
    calls: list[int] = []

    def lands_then_drops(netuid: int, uids: Sequence[int], weights: Sequence[float], key: int, wallet: Any) -> Submitted:
        calls.append(net.host.head_block)
        real(netuid, uids, weights, key, wallet)
        return Submitted(False, DROPPED)

    monkeypatch.setattr(net.host, "set_weights", lands_then_drops)
    sleeps: list[float] = []
    v = weights_validator(net, sleeps)
    head = net.host.head_block
    assert v.submit(head, v.score(head))
    assert len(calls) == 1 and len(net.host.weights) == 1 and sleeps == [1.0]
    assert v.store.last_weights_block() == head


def test_a_weight_set_lost_with_the_connection_is_retried_until_it_lands(monkeypatch: pytest.MonkeyPatch) -> None:
    net = network()
    real = net.host.set_weights
    calls: list[int] = []

    def drops_first(netuid: int, uids: Sequence[int], weights: Sequence[float], key: int, wallet: Any) -> Submitted:
        calls.append(net.host.head_block)
        if len(calls) == 1:
            raise ConnectionError("keepalive ping timeout")
        return real(netuid, uids, weights, key, wallet)

    monkeypatch.setattr(net.host, "set_weights", drops_first)
    sleeps: list[float] = []
    v = weights_validator(net, sleeps)
    head = net.host.head_block
    assert v.submit(head, v.score(head))
    assert len(calls) == 2 and len(net.host.weights) == 1 and sleeps == [1.0]


def test_a_chain_refusal_is_not_retried(monkeypatch: pytest.MonkeyPatch) -> None:
    net = network()
    calls: list[int] = []

    def refuses(netuid: int, uids: Sequence[int], weights: Sequence[float], key: int, wallet: Any) -> Submitted:
        calls.append(net.host.head_block)
        return Submitted(False, "SettingWeightsTooFast")

    monkeypatch.setattr(net.host, "set_weights", refuses)
    sleeps: list[float] = []
    v = weights_validator(net, sleeps)
    head = net.host.head_block
    assert not v.submit(head, v.score(head))
    assert len(calls) == 1 and sleeps == []


def test_an_unconfirmed_set_is_checked_on_chain_before_the_next_one(monkeypatch: pytest.MonkeyPatch) -> None:
    net = network()
    real = net.host.set_weights
    calls: list[int] = []

    def lands_silently(netuid: int, uids: Sequence[int], weights: Sequence[float], key: int, wallet: Any) -> Submitted:
        calls.append(net.host.head_block)
        if len(calls) == 1:
            net.host.head_block += 1  # the check reads the chain before the inclusion shows
            return Submitted(False, DROPPED)
        return real(netuid, uids, weights, key, wallet)

    monkeypatch.setattr(net.host, "set_weights", lands_silently)
    v = weights_validator(net, [])
    v.config = ValidatorConfig(
        netuid=NETUID, loaded=net.loaded, weights_interval=1_800, hotkey=net.validator, weights_retry_s=()
    )
    head = net.host.head_block
    assert not v.submit(head, v.score(head))  # unconfirmed: nothing on chain yet
    real(NETUID, [0], [1.0], 1, net.validator)  # it lands a block later
    assert v.submit(head + 5, v.score(head + 5))
    assert len(calls) == 1  # the chain said it landed: not sent again


# --- a request lost with the connection ----------------------------------------------------------


def test_the_watchdog_ends_a_loop_hung_on_a_lost_request() -> None:
    now = [0.0]
    exits: list[int] = []
    watchdog = Watchdog(600.0, exit=exits.append, clock=lambda: now[0])
    now[0] = 599.0
    assert not watchdog.check()
    watchdog.beat()
    now[0] = 1_199.0
    assert not watchdog.check() and not exits  # beating: never ends a slow but live loop
    now[0] = 1_200.0
    assert watchdog.check() and exits == [STALLED_EXIT]


def test_a_running_neuron_asks_the_node_for_its_head_once_per_block() -> None:
    class Counting(FnSource):
        heads: int = 0

        def head(self) -> int:
            self.heads += 1
            return super().head()

    live = Counting(subnets_fn=lambda block: {1: subnet(1, 10**12)}, head_block=1_000)
    now = [0.0]
    source = SnapshotSource(
        live, SnapshotSet(sqlite3.connect(":memory:")), window=200, head_ttl_s=6.0, clock=lambda: now[0]
    )
    for block in range(900, 950):
        source.subnets(block)
    assert live.heads == 1
    now[0] = 6.0
    source.subnets(990)
    assert live.heads == 2
