"""A miner on a lite node: its own snapshots serve the features, it commits every round when
history is missing or the archive refuses, and snapshot-served features match an archive's."""

from __future__ import annotations

import sqlite3
from collections.abc import Mapping

from forecast.miner import (
    ABSTAIN,
    BASELINE,
    STRATEGY,
    WARMUP,
    Miner,
    MinerConfig,
    miner_snapshotter,
)
from forecast.prune_model import features
from forecast.sim.actors import PointGuess
from forecast.sim.worlds import ClockedSource, fake_hotkey
from forecast.snapshots import SnapshotSet, SnapshotSource
from forecast.source import BLOCKS_PER_DAY, SourceView, SubnetNeurons, SubnetState
from forecast.strategies import Strategy, Trend
from forecast.targets import Instance, Prune, TargetFamily, build_families, round_layout
from forecast.targets.base import SNAPSHOT_GRID

from .fakes import LiteNode
from .world import NETUID, START, Net, network

HOTKEY = fake_hotkey("t-lite-miner")


class Refusing:
    """The metered archive after its budget is spent: every read raises."""

    def __init__(self) -> None:
        self.calls = 0

    def _refuse(self) -> None:
        self.calls += 1
        raise RuntimeError("budget_exhausted")

    def head(self) -> int:
        self._refuse()
        return 0

    def timestamp(self, block: int) -> float:
        self._refuse()
        return 0.0

    def block_at_or_after(self, timestamp: float) -> int:
        self._refuse()
        return 0

    def subnets(self, block: int) -> Mapping[int, SubnetState] | None:
        self._refuse()
        return None

    def burn(self, netuid: int, block: int) -> int | None:
        self._refuse()
        return None

    def neurons(self, netuid: int, block: int) -> SubnetNeurons | None:
        self._refuse()
        return None


class Failing:
    """A strategy whose every read fails, as the honest miner's did during the outage."""

    name = "failing"

    def forecast(self, family: TargetFamily, view: SourceView, instance: Instance, now: int) -> None:
        raise RuntimeError("State already discarded")


class OnGrid:
    """A world whose state only changes on the snapshot grid: the same state for an
    archive read at any block and for the snapshot recorded at the grid block before it."""

    def __init__(self, inner: SourceView) -> None:
        self.inner = inner

    def head(self) -> int:
        return self.inner.head()

    def timestamp(self, block: int) -> float:
        return self.inner.timestamp(block)

    def block_at_or_after(self, timestamp: float) -> int:
        return self.inner.block_at_or_after(timestamp)

    def subnets(self, block: int) -> Mapping[int, SubnetState] | None:
        return self.inner.subnets(block - block % SNAPSHOT_GRID)

    def burn(self, netuid: int, block: int) -> int | None:
        return self.inner.burn(netuid, block - block % SNAPSHOT_GRID)

    def neurons(self, netuid: int, block: int) -> SubnetNeurons | None:
        return self.inner.neurons(netuid, block - block % SNAPSHOT_GRID)


def lite_source(view: SourceView, archive: SourceView | None = None) -> SnapshotSource:
    return SnapshotSource(
        LiteNode(view),
        SnapshotSet(sqlite3.connect(":memory:")),
        window=200,
        tolerance=SNAPSHOT_GRID,
        archive=archive,
    )


def at_commit(net: Net, m: Miner, round_id: int = 2) -> None:
    """Poll once just after the round opens (the miner maps the open while it is in the
    lite window), then move to 20 blocks before the cutoff."""
    schedule = net.loaded.registry.schedule
    net.host.head_block = schedule.open(round_id) + 20
    assert m.step() is None
    net.host.head_block = schedule.cutoff(round_id) - 20


def lite_miner(net: Net, source: SnapshotSource, strategy: Strategy, *, fill_gaps: bool = True) -> Miner:
    net.host.register(HOTKEY, 2, fake_hotkey("t-lite-miner-ck"))
    families = build_families(net.loaded.registry, frozenset({NETUID}))
    return Miner(
        MinerConfig(netuid=NETUID, hotkey=HOTKEY, loaded=net.loaded, lead_blocks=25, fill_gaps=fill_gaps),
        host=net.host,
        source=source,
        timelock=net.beacon,
        strategy=strategy,
        wallet=HOTKEY,
        families=families,
        snapshotter=miner_snapshotter(source, families),
    )


def test_a_fresh_lite_miner_commits_on_time_with_no_history() -> None:
    net = network()
    source = lite_source(net.source)
    m = lite_miner(net, source, Trend())
    at_commit(net, m)
    built = m.step()  # LiteNode fails the test on any read older than its window
    assert built is not None and m.state.committed_round == 2
    assert any(c.hotkey == HOTKEY for c in net.host.published)
    counts = built.counts()
    assert counts[WARMUP] > 0  # history-dependent forecasts fell back to current state
    assert counts[ABSTAIN] <= len(built.slots) // 10
    assert source.missed > 0 and source.live_reads > 0


def test_a_refusing_archive_is_asked_once_and_the_round_still_commits() -> None:
    net = network()
    archive = Refusing()
    m = lite_miner(net, lite_source(net.source, archive=archive), Trend())
    at_commit(net, m)
    built = m.step()
    assert built is not None and m.state.committed_round == 2
    assert archive.calls == 1  # then it cools down instead of stalling every read


def test_failing_reads_fall_back_to_the_baseline_and_never_abstain_everything() -> None:
    net = network()
    m = lite_miner(net, lite_source(net.source), Failing())
    at_commit(net, m)
    built = m.step()
    assert built is not None and m.state.committed_round == 2
    counts = built.counts()
    assert counts[STRATEGY] == 0 and counts[BASELINE] + counts[WARMUP] > 0
    assert counts[ABSTAIN] < len(built.slots)


def test_a_deliberate_abstainer_keeps_its_abstentions_and_still_commits() -> None:
    net = network()
    m = lite_miner(net, lite_source(net.source), PointGuess(), fill_gaps=False)
    at_commit(net, m)
    built = m.step()
    assert built is not None and m.state.committed_round == 2
    assert all(
        slot is None for item, slot in zip(built.layout, built.slots, strict=True) if isinstance(item.family, Prune)
    )


def test_the_build_skips_the_strategy_once_its_time_is_up() -> None:
    net = network()
    m = lite_miner(net, lite_source(net.source), Trend())
    at_commit(net, m)
    readings = iter([0.0])  # the deadline is set at 0 s; every later reading is past it
    m.clock = lambda: next(readings, 1e12)
    built = m.step()
    assert built is not None and m.state.committed_round == 2
    assert built.counts()[STRATEGY] == 0


def test_a_round_whose_open_was_never_seen_is_skipped_and_the_next_one_commits() -> None:
    net = network()
    m = lite_miner(net, lite_source(net.source), Trend())
    net.host.head_block = net.loaded.registry.schedule.cutoff(2) - 20  # started late
    assert m.step() is None and m.state.committed_round is None
    at_commit(net, m, round_id=3)
    assert m.step() is not None and m.state.committed_round == 3


def test_an_open_mapped_at_the_window_edge_but_unread_is_not_committed_empty() -> None:
    net = network()
    source = lite_source(net.source)
    m = lite_miner(net, source, Trend())
    at_commit(net, m)
    source.snapshots.db.execute("DELETE FROM source_snapshots WHERE kind IN ('subnets', 'neurons')")
    source._memo.clear()  # pyright: ignore[reportPrivateUsage]
    m._opens.clear()  # pyright: ignore[reportPrivateUsage]
    assert m.step() is None and m.state.committed_round is None


def test_snapshot_served_features_match_archive_served_ones() -> None:
    net = network()
    world = OnGrid(net.world)
    archive = ClockedSource(world, now=lambda: net.host.head_block)
    lite = lite_source(archive)
    families = build_families(net.loaded.registry, frozenset({NETUID}))
    recorder = miner_snapshotter(lite, families)
    # record six days as the head passes, as a running miner would
    now = START + 6 * BLOCKS_PER_DAY + 137  # off the grid, like a real forecast block
    for head in range(START, now + 1, 100):
        net.host.head_block = head
        recorder.step()
    net.host.head_block = now
    assert lite.snapshots.span_blocks() >= 6 * BLOCKS_PER_DAY - SNAPSHOT_GRID

    layout = round_layout(families, archive, now - now % SNAPSHOT_GRID)
    prune = [item for item in layout if isinstance(item.family, Prune)]
    assert prune
    for item in prune:
        family = item.family
        assert isinstance(family, Prune)
        expected = features(archive, item.instance, now, family.horizon_blocks)
        assert expected is not None
        assert features(lite, item.instance, now, family.horizon_blocks) == expected
        earlier = features(archive, item.instance, now - BLOCKS_PER_DAY, family.horizon_blocks)
        assert features(lite, item.instance, now - BLOCKS_PER_DAY, family.horizon_blocks) == earlier
    # and the whole strategy on top of them, with history short enough for six days
    for item in layout:
        from_archive = Trend(recent_days=2.0).forecast(item.family, archive, item.instance, now)
        from_snapshots = Trend(recent_days=2.0).forecast(item.family, lite, item.instance, now)
        assert from_snapshots == from_archive, item.instance.key
    assert lite.archive_reads == 0


def test_the_incentive_change_is_neutral_until_a_day_is_recorded() -> None:
    net = network()
    lite = lite_source(net.source)
    families = build_families(net.loaded.registry, frozenset({NETUID}))
    now = START + 3 * BLOCKS_PER_DAY
    net.host.head_block = now
    miner_snapshotter(lite, families).step()
    layout = round_layout(families, lite, now)
    item = next(item for item in layout if isinstance(item.family, Prune))
    x = features(lite, item.instance, now, item.family.horizon_blocks)
    assert x is not None and x[7] == 0.0  # incentive_change_1d: no state a day back
