"""Validator-owned source snapshots: resolution without an archive node.

A lite node keeps state for only the last few hundred blocks, and the public archive
meters historical reads until it refuses them. So the validator records the source state
its families will need while that state is still at the head, and later reads it back
from its own SQLite store:

    SnapshotSet      the recorded reads, keyed by (kind, netuid, block), zlib-compressed
                     JSON (never pickle: a snapshot set is meant to be shared and audited)
    SnapshotSource   a `SourceView` that answers from the set, falls back to the live node
                     only for blocks within `window` of its finalized head, and records
                     every live answer; with no live node it replays the set alone
    Snapshotter      walks the due points (each family's grid, `snapshot_blocks`) as the
                     head passes them, so baselines built from history find their data

A read that is neither in the set nor within the window answers None (or raises
`StatePruned` for a block time), and the caller voids or abstains, exactly as it does
when the chain has no data. Every recorded value is a pure function of finalized chain
state, so two validators that were online over the same blocks hold the same set, and
`scripts/recompute_round.py` rebuilds a round's score table from the set alone.
"""

from __future__ import annotations

import json
import logging
import sqlite3
import zlib
from collections.abc import Callable, Mapping, Sequence
from typing import Any, Protocol

from .source import NeuronState, SourceView, SubnetNeurons, SubnetState

log = logging.getLogger("forecast.snapshots")

# A lite node prunes state older than 256 blocks by default; stay well inside that.
DEFAULT_WINDOW = 200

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
    Without it the source only replays the set: that is how a round is recomputed."""

    def __init__(
        self,
        live: SourceView | None,
        snapshots: SnapshotSet,
        *,
        window: int = DEFAULT_WINDOW,
    ) -> None:
        if window < 0:
            raise ValueError(f"state window {window} is negative")
        self.live = live
        self.snapshots = snapshots
        self.window = window
        self.live_reads = 0
        self.missed = 0

    def head(self) -> int:
        if self.live is not None:
            return self.live.head()
        latest = self.snapshots.latest_block()
        return 0 if latest is None else latest

    def _readable(self, block: int) -> bool:
        if self.live is None:
            return False
        head = self.live.head()
        return 0 <= head - block <= self.window

    def _read(
        self,
        kind: str,
        netuid: int,
        block: int,
        live: Callable[[SourceView], Any],
        encode: Callable[[Any], Any],
        decode: Callable[[Any], Any],
    ) -> Any:
        stored = self.snapshots.get(kind, netuid, block)
        if stored is not _MISSING:
            return decode(stored)
        if self.live is None or not self._readable(block):
            self.missed += 1
            return None
        value = live(self.live)
        self.live_reads += 1
        self.snapshots.put(kind, netuid, block, encode(value))
        return value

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
        stored = self.snapshots.get(TIMESTAMP, NO_NETUID, block)
        if stored is not _MISSING:
            return float(stored)
        if self.live is None or not self._readable(block):
            raise StatePruned(f"no timestamp for source block {block}: outside the state window")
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
            raise StatePruned(f"no source block recorded for time {timestamp:.3f}")
        head = self.live.head()
        if self.timestamp(head) < timestamp:
            raise SourceBehind(f"source head {head} is still before time {timestamp:.3f}")
        low = max(0, head - self.window)
        if self.timestamp(low) >= timestamp and low > 0:
            raise StatePruned(f"time {timestamp:.3f} is before the state window starting at block {low}")
        while low < head:
            mid = (low + head) // 2
            if self.timestamp(mid) >= timestamp:
                head = mid
            else:
                low = mid + 1
        self.snapshots.put(BLOCK_AT, NO_NETUID, key, low)
        return low


class SnapshotFamily(Protocol):
    """What the snapshotter needs from a target family."""

    def snapshot_blocks(self, low: int, high: int) -> Sequence[int]: ...

    def record(self, view: SourceView, block: int) -> None: ...


class Snapshotter:
    """Records each family's due points as the finalized head passes them."""

    def __init__(self, source: SnapshotSource, families: Sequence[SnapshotFamily]) -> None:
        self.source = source
        self.families = families

    def step(self) -> int:
        """Record every due point inside the window that is not recorded yet; the count."""
        if self.source.live is None:
            return 0
        head = self.source.head()
        low = max(0, head - self.source.window)
        points = sorted({b for f in self.families for b in f.snapshot_blocks(low, head)})
        done = 0
        for block in points:
            if self.source.snapshots.point_done(block):
                continue
            for family in self.families:
                if block in family.snapshot_blocks(block, block):
                    family.record(self.source, block)
            self.source.snapshots.mark_point(block)
            done += 1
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
