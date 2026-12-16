"""Validator-owned source snapshots: resolution without an archive node.

A lite node keeps state for only the last few hundred blocks, and the public archive
meters historical reads until it refuses them. So the validator records the source state
its families will need while that state is still at the head, and later reads it back
from its own SQLite store:

    SnapshotSet      the recorded reads, keyed by (kind, netuid, block), zlib-compressed
                     JSON (never pickle: a snapshot set is meant to be shared and audited)
    SnapshotSource   a `SourceView` that answers from the set, falls back to the live node
                     only for blocks within `window` of its finalized head, and records
                     every live answer; with no live node it replays the set alone. A
                     miner's source may also serve an older block from the nearest
                     recorded one (`tolerance`) and, last, from an archive (`archive`)
    Snapshotter      walks the due points (each family's grid, `snapshot_blocks`) as the
                     head passes them, so baselines built from history find their data,
                     and backfills the points a dropped connection or a sleeping host
                     missed while the live node still serves them (`reach`)

An exact read older than the window is asked of the live node anyway, up to `reach`
blocks back: most public lite nodes keep far more state than the window assumes, and a
host that slept through a round's open can still read that open exactly. A read the node
refuses for want of state counts as missing; a dropped connection raises, so the caller
retries rather than recording an absence.

A read that is neither in the set nor within reach answers None (or raises
`StatePruned` for a block time), and the caller voids or abstains, exactly as it does
when the chain has no data. Every recorded value is a pure function of finalized chain
state, so two validators that were online over the same blocks hold the same set, and
`scripts/recompute_round.py` rebuilds a round's score table from the set alone.
"""

from __future__ import annotations

import json
import logging
import sqlite3
import time
import zlib
from collections.abc import Callable, Generator, Mapping, Sequence
from contextlib import contextmanager
from typing import Any, Protocol

from .source import NeuronState, SourceView, SubnetNeurons, SubnetState, connection_lost

log = logging.getLogger("forecast.snapshots")

# A lite node prunes state older than 256 blocks by default; stay well inside that.
DEFAULT_WINDOW = 200
# How far back an exact read may still ask the live node, past the window. finney's public
# entrypoint served state 3,000 blocks back when measured; a node that has pruned it
# refuses, and the read falls through to the archive or counts as missing.
DEFAULT_REACH = 7_200
# Points older than the window the snapshotter backfills per step: each costs a few slow
# reads, and a miner near its cutoff must not stall behind a day of them.
BACKFILL_PER_STEP = 1
# How long a running neuron reuses the live head it last read: under one block.
HEAD_TTL_S = 6.0
# After a failed archive read, serve snapshots alone for this long before trying it again:
# a metered archive that refuses one read refuses the next hundred too.
ARCHIVE_COOLDOWN_S = 600.0
# Decoded reads kept in memory; a neuron table decodes to a few hundred objects.
MEMO_ENTRIES = 2_048

SCHEMA = """
CREATE TABLE IF NOT EXISTS source_snapshots (
    kind TEXT NOT NULL,
    netuid INTEGER NOT NULL,
    block INTEGER NOT NULL,
    value BLOB NOT NULL,
    PRIMARY KEY (kind, netuid, block)
);
CREATE TABLE IF NOT EXISTS snapshot_points (block INTEGER PRIMARY KEY);
"""

SUBNETS = "subnets"
NEURONS = "neurons"
TIMESTAMP = "ts"
# block_at_or_after answers, keyed by the timestamp in milliseconds: the host-to-source
# mapping of every round must replay without the live node.
BLOCK_AT = "at"
NO_NETUID = -1
_MISSING = object()


class StatePruned(LookupError):
    """A block older than the live node's state window that the snapshot set lacks."""


class SourceBehind(LookupError):
    """The asked time is past the source's finalized head: wait rather than extrapolate,
    so the host-to-source mapping never depends on when a validator asked."""


def _encode_subnets(value: Mapping[int, SubnetState] | None) -> Any:
    if value is None:
        return None
    return [
        [s.netuid, s.burn_rao, s.tao_in_rao, s.tempo, s.immunity_period, s.num_uids, s.max_uids]
        for s in sorted(value.values(), key=lambda s: s.netuid)
    ]


def _decode_subnets(raw: Any) -> Mapping[int, SubnetState] | None:
    if raw is None:
        return None
    return {int(row[0]): SubnetState(*(int(v) for v in row)) for row in raw}


def _encode_neurons(value: SubnetNeurons | None) -> Any:
    if value is None:
        return None
    return {
        "netuid": value.netuid,
        "block": value.block,
        "tempo": value.tempo,
        "immunity_period": value.immunity_period,
        "price_tao": value.price_tao,
        "neurons": [
            [
                n.uid,
                n.hotkey,
                n.coldkey,
                n.emission_rao,
                n.validator_permit,
                n.block_at_registration,
                n.incentive,
                n.last_update,
                n.is_owner,
            ]
            for n in value.neurons
        ],
    }


def _decode_neurons(raw: Any) -> SubnetNeurons | None:
    if raw is None:
        return None
    return SubnetNeurons(
        netuid=int(raw["netuid"]),
        block=int(raw["block"]),
        tempo=int(raw["tempo"]),
        immunity_period=int(raw["immunity_period"]),
        price_tao=float(raw["price_tao"]),
        neurons=tuple(
            NeuronState(
                uid=int(r[0]),
                hotkey=str(r[1]),
                coldkey=str(r[2]),
                emission_rao=float(r[3]),
                validator_permit=bool(r[4]),
                block_at_registration=int(r[5]),
                incentive=float(r[6]),
                last_update=int(r[7]),
                is_owner=bool(r[8]),
            )
            for r in raw["neurons"]
        ),
    )


class SnapshotSet:
    """The recorded source reads, in a table of the validator's own store (or any SQLite
    file holding the same table, such as one exported for an auditor)."""

    def __init__(self, db: sqlite3.Connection) -> None:
        self.db = db
        self.db.executescript(SCHEMA)

    @classmethod
    def load(cls, path: str) -> SnapshotSet:
        """An in-memory copy of the set in another file, which is opened read only."""
        source = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        try:
            memory = sqlite3.connect(":memory:")
            source.backup(memory)
        finally:
            source.close()
        return cls(memory)

    def get(self, kind: str, netuid: int, block: int) -> Any:
        """The decoded JSON value, or `_MISSING` when nothing was recorded."""
        row = self.db.execute(
            "SELECT value FROM source_snapshots WHERE kind = ? AND netuid = ? AND block = ?",
            (kind, netuid, block),
        ).fetchone()
        return _MISSING if row is None else json.loads(zlib.decompress(bytes(row[0])))

    def get_at_or_before(self, kind: str, netuid: int, block: int, low: int) -> tuple[int, Any] | None:
        """The newest recorded (block, decoded value) in [low, block], or None."""
        row = self.db.execute(
            "SELECT block, value FROM source_snapshots WHERE kind = ? AND netuid = ? AND block BETWEEN ? AND ?"
            " ORDER BY block DESC LIMIT 1",
            (kind, netuid, low, block),
        ).fetchone()
        return None if row is None else (int(row[0]), json.loads(zlib.decompress(bytes(row[1]))))

    def span_blocks(self) -> int:
        """Blocks between the oldest and newest recorded state: how much history the set holds."""
        row = self.db.execute(
            "SELECT MIN(block), MAX(block) FROM source_snapshots WHERE kind IN (?, ?)", (SUBNETS, NEURONS)
        ).fetchone()
        return 0 if row[0] is None else int(row[1]) - int(row[0])

    def put(self, kind: str, netuid: int, block: int, value: Any) -> None:
        blob = zlib.compress(json.dumps(value, sort_keys=True, separators=(",", ":")).encode())
        with self.db:
            self.db.execute(
                "INSERT OR REPLACE INTO source_snapshots VALUES (?, ?, ?, ?)", (kind, netuid, block, blob)
            )

    def count(self) -> int:
        return int(self.db.execute("SELECT COUNT(*) FROM source_snapshots").fetchone()[0])

    def latest_block(self) -> int | None:
        row = self.db.execute(
            "SELECT MAX(block) FROM source_snapshots WHERE kind IN (?, ?)", (SUBNETS, NEURONS)
        ).fetchone()
        return None if row[0] is None else int(row[0])

    def point_done(self, block: int) -> bool:
        return self.db.execute("SELECT 1 FROM snapshot_points WHERE block = ?", (block,)).fetchone() is not None

    def mark_point(self, block: int) -> None:
        with self.db:
            self.db.execute("INSERT OR IGNORE INTO snapshot_points VALUES (?)", (block,))

    def copy_into(self, other: SnapshotSet) -> int:
        """Every recorded read, written into `other`: how an auditor gets the set."""
        rows = self.db.execute("SELECT kind, netuid, block, value FROM source_snapshots").fetchall()
        with other.db:
            other.db.executemany("INSERT OR REPLACE INTO source_snapshots VALUES (?, ?, ?, ?)", rows)
        return len(rows)


class SnapshotSource:
    """A `SourceView` over the snapshot set, recording what it reads from a lite node.

    `live` is any `SourceView` (a `ChainSource` on a lite node, a replay, a test world).
    Without it the source only replays the set: that is how a round is recomputed.

    A validator keeps the defaults, so every answer is exact. A miner, whose features only
    need recent history to be close, sets `tolerance`: a block older than the window that
    was never recorded is served from the newest recorded block at most `tolerance` before
    it. With `reach`, an exact read (tolerance 0) older than the window asks the live node
    anyway, up to `reach` blocks behind its head. `archive` is read last, for blocks still
    missing; a failed archive read is logged, and the archive is left alone for
    `archive_cooldown_s` so one refusal never stalls a round."""

    def __init__(
        self,
        live: SourceView | None,
        snapshots: SnapshotSet,
        *,
        window: int = DEFAULT_WINDOW,
        tolerance: int = 0,
        reach: int = 0,
        archive: SourceView | None = None,
        archive_cooldown_s: float = ARCHIVE_COOLDOWN_S,
        head_ttl_s: float = 0.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if window < 0:
            raise ValueError(f"state window {window} is negative")
        if tolerance < 0:
            raise ValueError(f"snapshot tolerance {tolerance} is negative")
        if reach < 0:
            raise ValueError(f"state reach {reach} is negative")
        self.live = live
        self.snapshots = snapshots
        self.window = window
        self.tolerance = tolerance
        self.reach = reach
        self.archive = archive
        self.archive_cooldown_s = archive_cooldown_s
        self._clock = clock
        self._archive_resumes = 0.0
        # Every unrecorded read needs the live head; on a lossy link each ask is a slow
        # round trip, and a build makes hundreds. The head moves once per block (12 s).
        self.head_ttl_s = head_ttl_s
        self._head: tuple[float, int] | None = None
        self._memo: dict[tuple[str, int, int], Any] = {}
        self.live_reads = 0
        self.near_reads = 0
        self.archive_reads = 0
        self.deep_reads = 0
        self.missed = 0

    def head(self) -> int:
        if self.live is not None:
            return self._live_head()
        latest = self.snapshots.latest_block()
        return 0 if latest is None else latest

    def _live_head(self) -> int:
        live = self.live
        if live is None:
            raise RuntimeError("no live node to ask for its head")
        now = self._clock()
        if self._head is not None and now - self._head[0] < self.head_ttl_s:
            return self._head[1]
        head = live.head()
        self._head = (now, head)
        return head

    @contextmanager
    def exact(self) -> Generator[None]:
        """Reads inside answer only from the very block asked: for a round's instance set,
        which has to match the validators' exactly."""
        with self.within(0):
            yield

    @contextmanager
    def within(self, tolerance: int) -> Generator[None]:
        """Reads inside may answer from the newest recorded block at most `tolerance`
        before the one asked (0 is `exact`)."""
        if tolerance < 0:
            raise ValueError(f"snapshot tolerance {tolerance} is negative")
        saved, self.tolerance = self.tolerance, tolerance
        try:
            yield
        finally:
            self.tolerance = saved

    def _reachable(self, block: int, head: int | None) -> bool:
        """Past the window but within `reach` of the live head: worth asking the node."""
        return self.live is not None and head is not None and self.window < head - block <= self.reach

    def _from_deep(self, what: str, read: Callable[[SourceView], Any]) -> Any:
        """The live node's answer for a block past the window, or `_MISSING` when it no
        longer holds that state. A dropped connection raises: an absence recorded now
        would void a round that a retry a minute later reads in full."""
        live = self.live
        if live is None:
            return _MISSING
        try:
            value = read(live)
        except Exception as error:
            if connection_lost(error):
                raise
            log.info("live node has no state for %s (%s: %s)", what, type(error).__name__, error)
            return _MISSING
        self.deep_reads += 1
        return value

    def _remember(self, key: tuple[str, int, int], value: Any) -> Any:
        if len(self._memo) >= MEMO_ENTRIES:
            self._memo.clear()
        self._memo[key] = value
        return value

    def _from_archive(self, what: str, read: Callable[[SourceView], Any]) -> Any:
        """The archive's answer, or `_MISSING` when there is none or it failed."""
        if self.archive is None or self._clock() < self._archive_resumes:
            return _MISSING
        try:
            value = read(self.archive)
        except Exception as error:  # any refusal (budget, pruned state, network) means: no data
            self._archive_resumes = self._clock() + self.archive_cooldown_s
            log.warning(
                "archive read of %s failed (%s: %s); snapshots only for the next %.0f s",
                what, type(error).__name__, error, self.archive_cooldown_s,
            )
            return _MISSING
        self.archive_reads += 1
        return value

    def _read(
        self,
        kind: str,
        netuid: int,
        block: int,
        live: Callable[[SourceView], Any],
        encode: Callable[[Any], Any],
        decode: Callable[[Any], Any],
    ) -> Any:
        key = (kind, netuid, block)
        if key in self._memo:
            return self._memo[key]
        stored = self.snapshots.get(kind, netuid, block)
        if stored is not _MISSING:
            return self._remember(key, decode(stored))
        head = self._live_head() if self.live is not None else None
        if self.live is not None and head is not None and 0 <= head - block <= self.window:
            value = live(self.live)
            self.live_reads += 1
            self.snapshots.put(kind, netuid, block, encode(value))
            return value
        if head is not None and block > head:
            self.missed += 1  # not produced yet: never answered from an older block
            return None
        if self.tolerance > 0:
            near_key = (f"near:{kind}", netuid, block)
            if near_key in self._memo:
                return self._memo[near_key]
            near = self.snapshots.get_at_or_before(kind, netuid, block, block - self.tolerance)
            if near is not None:
                self.near_reads += 1
                return self._remember(near_key, decode(near[1]))
        elif self._reachable(block, head):
            value = self._from_deep(f"{kind} {netuid} at {block}", live)
            # An empty subnet map is a node answering from state it no longer holds.
            if value is not _MISSING and not (kind == SUBNETS and not value):
                self.snapshots.put(kind, netuid, block, encode(value))
                return value
        value = self._from_archive(f"{kind} {netuid} at {block}", live)
        if value is not _MISSING:
            self.snapshots.put(kind, netuid, block, encode(value))
            return value
        self.missed += 1
        return None

    def subnets(self, block: int) -> Mapping[int, SubnetState] | None:
        value: Mapping[int, SubnetState] | None = self._read(
            SUBNETS, NO_NETUID, block, lambda v: v.subnets(block), _encode_subnets, _decode_subnets
        )
        return value

    def burn(self, netuid: int, block: int) -> int | None:
        # The subnet map carries every burn, so one recorded read serves them all.
        state = self.subnets(block)
        if state is None or netuid not in state:
            return None
        return state[netuid].burn_rao

    def neurons(self, netuid: int, block: int) -> SubnetNeurons | None:
        value: SubnetNeurons | None = self._read(
            NEURONS, netuid, block, lambda v: v.neurons(netuid, block), _encode_neurons, _decode_neurons
        )
        return value

    def timestamp(self, block: int) -> float:
        return self._timestamp(block, None if self.live is None else self._live_head())

    def _timestamp(self, block: int, head: int | None) -> float:
        """The time of `block`, readable live when it is within the window of `head`. A
        search passes the head it started from, so a block produced mid-search never
        pushes the low end of its range out of the window."""
        stored = self.snapshots.get(TIMESTAMP, NO_NETUID, block)
        if stored is not _MISSING:
            return float(stored)
        if self._reachable(block, head):
            deep = self._from_deep(f"the time of block {block}", lambda v: v.timestamp(block))
            if deep is not _MISSING:
                self.snapshots.put(TIMESTAMP, NO_NETUID, block, float(deep))
                return float(deep)
        if self.live is None or head is None or not 0 <= head - block <= self.window:
            archived = self._from_archive(f"the time of block {block}", lambda v: v.timestamp(block))
            if archived is _MISSING:
                raise StatePruned(f"no timestamp for source block {block}: outside the state window")
            self.snapshots.put(TIMESTAMP, NO_NETUID, block, float(archived))
            return float(archived)
        value = float(self.live.timestamp(block))
        self.snapshots.put(TIMESTAMP, NO_NETUID, block, value)
        return value

    def block_at_or_after(self, timestamp: float) -> int:
        """The first block at or after `timestamp`, searched only within the state window.

        A time past the finalized head raises `SourceBehind`; a time older than the
        window answers from the set or raises `StatePruned`."""
        key = round(timestamp * 1000)
        stored = self.snapshots.get(BLOCK_AT, NO_NETUID, key)
        if stored is not _MISSING:
            return int(stored)
        if self.live is None:
            return self._archived_block_at(key, timestamp, f"no source block recorded for time {timestamp:.3f}")
        head = self._live_head()
        start = head
        if self._timestamp(head, start) < timestamp:
            raise SourceBehind(f"source head {head} is still before time {timestamp:.3f}")
        low = max(0, head - self.window)
        if self._timestamp(low, start) >= timestamp and low > 0:
            deep_low = max(0, head - self.reach)
            if deep_low >= low or not self._deep_time_before(deep_low, start, timestamp):
                return self._archived_block_at(
                    key, timestamp, f"time {timestamp:.3f} is before the state window starting at block {low}"
                )
            low = deep_low
        while low < head:
            mid = (low + head) // 2
            if self._timestamp(mid, start) >= timestamp:
                head = mid
            else:
                low = mid + 1
        self.snapshots.put(BLOCK_AT, NO_NETUID, key, low)
        return low

    def _deep_time_before(self, block: int, head: int, timestamp: float) -> bool:
        """Whether the live node still holds `block`'s time and it is before `timestamp`,
        so a search from there finds the block at `timestamp` exactly."""
        try:
            return self._timestamp(block, head) < timestamp
        except StatePruned:
            return False

    def _archived_block_at(self, key: int, timestamp: float, why: str) -> int:
        block = self._from_archive(f"the block at time {timestamp:.3f}", lambda v: v.block_at_or_after(timestamp))
        if block is _MISSING:
            raise StatePruned(why)
        self.snapshots.put(BLOCK_AT, NO_NETUID, key, int(block))
        return int(block)


class SnapshotFamily(Protocol):
    """What the snapshotter needs from a target family."""

    def snapshot_blocks(self, low: int, high: int) -> Sequence[int]: ...

    def record(self, view: SourceView, block: int) -> None: ...


class Snapshotter:
    """Records each family's due points as the finalized head passes them, and backfills
    the ones a dropped connection or a sleeping host missed while the live node still
    serves them (the source's `reach`), at most `backfill_per_step` of those per step."""

    def __init__(
        self,
        source: SnapshotSource,
        families: Sequence[SnapshotFamily],
        *,
        backfill_per_step: int = BACKFILL_PER_STEP,
    ) -> None:
        self.source = source
        self.families = families
        self.backfill_per_step = backfill_per_step

    def step(self, *, backfill: bool = True) -> int:
        """Record every due point inside the window that is not recorded yet, then (with
        `backfill`) up to `backfill_per_step` missed ones older than it, newest first; the
        count. A dropped connection raises, leaving the point unmarked for the next step."""
        if self.source.live is None:
            return 0
        head = self.source.head()
        window_low = max(0, head - self.source.window)
        low = max(0, head - max(self.source.window, self.source.reach))
        due = sorted(
            (b for b in {b for f in self.families for b in f.snapshot_blocks(low, head)}),
            reverse=True,
        )
        missing = [b for b in due if not self.source.snapshots.point_done(b)]
        recent = sorted(b for b in missing if b >= window_low)
        older = [b for b in missing if b < window_low][: self.backfill_per_step] if backfill else []
        done = 0
        # Every recorded value must be the exact state at its block, as a validator's is.
        with self.source.exact():
            for block in [*recent, *older]:
                for family in self.families:
                    if block in family.snapshot_blocks(block, block):
                        family.record(self.source, block)
                self.source.snapshots.mark_point(block)
                done += 1
        if older:
            log.info("backfilled snapshot points %s (missed while offline)", ", ".join(map(str, older)))
        if done:
            log.info("recorded %d snapshot points up to source block %d", done, head)
        return done


def grid_blocks(low: int, high: int, step: int, offset: int = 0) -> list[int]:
    """Blocks b in [low, high] with b = offset (mod step), b >= 0."""
    if step <= 0 or high < low:
        return []
    low = max(0, low)
    first = low + (offset - low) % step
    return list(range(first, high + 1, step))
