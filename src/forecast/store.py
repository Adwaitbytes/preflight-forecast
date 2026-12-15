"""The validator's local SQLite store: a cache of what it read and decided per round.

Everything in it can be rebuilt from the chain and drand (MECHANISM.md 6.1), so losing it
costs only re-reading. It exists so a restart does not redo hundreds of archive reads, and
so the score table can be audited after the fact. One transaction per round snapshot, so a
crash never leaves a half-filed round.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .admission import Admission, Opened, Opening, SealedCommitment
from .codec import Prob, Quantiles, Slot, SlotKind
from .engine import InstanceRecord, Miner
from .snapshots import SnapshotSet
from .targets.base import Instance, Truth

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS rounds (
    round_id INTEGER PRIMARY KEY,
    cutoff_block INTEGER NOT NULL,
    cutoff_time REAL NOT NULL,
    source_open INTEGER NOT NULL,
    source_cutoff INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS participants (
    round_id INTEGER NOT NULL,
    hotkey TEXT NOT NULL,
    uid INTEGER NOT NULL,
    coldkey TEXT NOT NULL,
    PRIMARY KEY (round_id, hotkey)
);
CREATE TABLE IF NOT EXISTS commitments (
    round_id INTEGER NOT NULL,
    hotkey TEXT NOT NULL,
    block INTEGER NOT NULL,
    encrypted BLOB,
    digest TEXT,
    reveal_round INTEGER,
    admission TEXT NOT NULL,
    opening TEXT,
    attempts INTEGER NOT NULL DEFAULT 0,
    slots TEXT,
    PRIMARY KEY (round_id, hotkey)
);
CREATE TABLE IF NOT EXISTS instances (
    round_id INTEGER NOT NULL,
    slot INTEGER NOT NULL,
    family_id TEXT NOT NULL,
    key TEXT NOT NULL,
    kind TEXT NOT NULL,
    transform TEXT NOT NULL,
    resolution_round INTEGER NOT NULL,
    resolve_block INTEGER NOT NULL,
    persistence REAL,
    b1 TEXT,
    instance TEXT NOT NULL,
    truth TEXT,
    void INTEGER NOT NULL DEFAULT 0,
    resolved INTEGER NOT NULL DEFAULT 0,
    scored INTEGER NOT NULL DEFAULT 1,
    PRIMARY KEY (round_id, slot)
);
CREATE TABLE IF NOT EXISTS round_owners (
    round_id INTEGER PRIMARY KEY,
    owner_hotkey TEXT
);
CREATE TABLE IF NOT EXISTS round_scores (
    round_id INTEGER PRIMARY KEY,
    sha256 TEXT NOT NULL,
    score_table TEXT NOT NULL,
    published INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS weights_log (
    block INTEGER PRIMARY KEY,
    sha256 TEXT NOT NULL,
    weights TEXT NOT NULL,
    submitted INTEGER NOT NULL
);
"""

ADMITTED = "admitted"


def slot_to_json(slot: Slot) -> Any:
    if isinstance(slot, Quantiles):
        return {"q": list(slot.values)}
    if isinstance(slot, Prob):
        return {"p": slot.p}
    return None


def slot_from_json(value: Any) -> Slot:
    if value is None:
        return None
    if "q" in value:
        return Quantiles(values=tuple(float(v) for v in value["q"]))
    return Prob(p=float(value["p"]))


def _truth_from_json(value: Any) -> Truth | None:
    if value is None or isinstance(value, bool):
        return value
    return float(value)


@dataclass(frozen=True)
class NewInstance:
    record: InstanceRecord
    instance: Instance
    resolve_block: int


@dataclass(frozen=True)
class Pending:
    round_id: int
    slot: int
    family_id: str
    instance: Instance
    resolve_block: int
    source_cutoff: int
    source_open: int = -1
    resolution_round: int = 0


class Store:
    def __init__(self, path: Path | str) -> None:
        self.db = sqlite3.connect(str(path))
        self.db.executescript(SCHEMA)
        columns = {str(r[1]) for r in self.db.execute("PRAGMA table_info(instances)")}
        if "scored" not in columns:  # a store filed before scoring subsets
            with self.db:
                self.db.execute("ALTER TABLE instances ADD COLUMN scored INTEGER NOT NULL DEFAULT 1")

    def close(self) -> None:
        self.db.close()

    @property
    def snapshots(self) -> SnapshotSet:
        """The source snapshots recorded into this store (snapshots.py)."""
        return SnapshotSet(self.db)

    # --- meta ----------------------------------------------------------------------------

    def check_meta(self, key: str, value: str) -> None:
        """Pin a value (the registry hash, the netuid) to this store; a store filed under
        other rules is refused rather than silently mixed."""
        row = self.db.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        if row is None:
            with self.db:
                self.db.execute("INSERT INTO meta (key, value) VALUES (?, ?)", (key, value))
        elif row[0] != value:
            raise ValueError(f"this store was filed with {key}={row[0]}, not {value}")

    def meta(self, key: str) -> str | None:
        row = self.db.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        return None if row is None else str(row[0])

    # --- rounds --------------------------------------------------------------------------

    def last_round(self) -> int | None:
        row = self.db.execute("SELECT MAX(round_id) FROM rounds").fetchone()
        return None if row[0] is None else int(row[0])

    def has_round(self, round_id: int) -> bool:
        return self.db.execute("SELECT 1 FROM rounds WHERE round_id = ?", (round_id,)).fetchone() is not None

    def admitted_digests(self) -> frozenset[str]:
        rows = self.db.execute("SELECT digest FROM commitments WHERE admission = ?", (ADMITTED,))
        return frozenset(str(r[0]) for r in rows)

    def save_round(
        self,
        round_id: int,
        *,
        cutoff_block: int,
        cutoff_time: float,
        source_open: int,
        source_cutoff: int,
        participants: Mapping[str, tuple[int, str]],
        admission: Admission,
        commitment_blocks: Mapping[str, int],
        instances: Sequence[NewInstance],
    ) -> None:
        with self.db:
            self.db.execute(
                "INSERT INTO rounds VALUES (?, ?, ?, ?, ?)",
                (round_id, cutoff_block, cutoff_time, source_open, source_cutoff),
            )
            self.db.executemany(
                "INSERT INTO participants VALUES (?, ?, ?, ?)",
                [(round_id, hk, uid, ck) for hk, (uid, ck) in sorted(participants.items())],
            )
            self.db.executemany(
                "INSERT INTO commitments (round_id, hotkey, block, encrypted, digest, reveal_round, admission)"
                " VALUES (?, ?, ?, ?, ?, ?, ?)",
                [
                    (round_id, s.hotkey, s.block, s.encrypted, s.digest, s.reveal_round, ADMITTED)
                    for s in admission.admitted.values()
                ]
                + [
                    (round_id, hk, commitment_blocks.get(hk, 0), None, None, None, reason.value)
                    for hk, reason in sorted(admission.rejected.items())
                ],
            )
            self.db.executemany(
                "INSERT INTO instances (round_id, slot, family_id, key, kind, transform,"
                " resolution_round, resolve_block, persistence, b1, instance)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                [
                    (
                        round_id,
                        n.record.slot,
                        n.record.family_id,
                        n.record.key,
                        n.record.kind.value,
                        n.record.transform,
                        n.record.resolution_round,
                        n.resolve_block,
                        n.record.persistence,
                        json.dumps(slot_to_json(n.record.b1)),
                        json.dumps(n.instance.__dict__, sort_keys=True),
                    )
                    for n in instances
                ],
            )

    def first_round(self) -> int | None:
        row = self.db.execute("SELECT MIN(round_id) FROM rounds").fetchone()
        return None if row[0] is None else int(row[0])

    def save_owner(self, round_id: int, owner_hotkey: str | None) -> None:
        with self.db:
            self.db.execute("INSERT OR REPLACE INTO round_owners VALUES (?, ?)", (round_id, owner_hotkey))

    def round_owner(self, round_id: int) -> str | None:
        row = self.db.execute("SELECT owner_hotkey FROM round_owners WHERE round_id = ?", (round_id,)).fetchone()
        return None if row is None or row[0] is None else str(row[0])

    def roster(self, round_id: int) -> list[Miner]:
        """Who held a UID at the round's cutoff, with their coldkeys."""
        rows = self.db.execute(
            "SELECT hotkey, uid, coldkey FROM participants WHERE round_id = ? ORDER BY uid", (round_id,)
        )
        return [Miner(str(r[0]), int(r[1]), str(r[2]) or str(r[0])) for r in rows]

    # --- openings ------------------------------------------------------------------------

    def sealed_to_open(self, max_attempts: int) -> list[tuple[int, SealedCommitment]]:
        rows = self.db.execute(
            "SELECT round_id, hotkey, block, encrypted, reveal_round FROM commitments"
            " WHERE admission = ? AND opening IS NULL AND attempts < ?"
            " ORDER BY round_id, hotkey",
            (ADMITTED, max_attempts),
        )
        return [(int(r[0]), SealedCommitment(str(r[1]), int(r[2]), bytes(r[3]), int(r[4]))) for r in rows]

    def save_opening(self, round_id: int, hotkey: str, opened: Opened, *, final: bool) -> None:
        """Record an opening. A failure that may be transient (drand unreachable) only
        counts an attempt until `final`, so one flaky fetch does not zero a miner."""
        with self.db:
            if opened.status is Opening.OK and opened.payload is not None:
                slots = json.dumps([slot_to_json(s) for s in opened.payload.slots])
                self.db.execute(
                    "UPDATE commitments SET opening = ?, slots = ? WHERE round_id = ? AND hotkey = ?",
                    (opened.status.value, slots, round_id, hotkey),
                )
            elif final:
                self.db.execute(
                    "UPDATE commitments SET opening = ?, attempts = attempts + 1"
                    " WHERE round_id = ? AND hotkey = ?",
                    (opened.status.value, round_id, hotkey),
                )
            else:
                self.db.execute(
                    "UPDATE commitments SET attempts = attempts + 1 WHERE round_id = ? AND hotkey = ?",
                    (round_id, hotkey),
                )

    def attempts(self, round_id: int, hotkey: str) -> int:
        row = self.db.execute(
            "SELECT attempts FROM commitments WHERE round_id = ? AND hotkey = ?", (round_id, hotkey)
        ).fetchone()
        return 0 if row is None else int(row[0])

    def commitment_summary(self, round_id: int) -> dict[str, str]:
        rows = self.db.execute(
            "SELECT hotkey, admission, opening FROM commitments WHERE round_id = ? ORDER BY hotkey",
            (round_id,),
        )
        return {str(r[0]): str(r[2] if r[2] is not None else r[1]) for r in rows}

    # --- resolution ----------------------------------------------------------------------

    def unresolved(self) -> list[Pending]:
        rows = self.db.execute(
            "SELECT i.round_id, i.slot, i.family_id, i.instance, i.resolve_block, r.source_cutoff,"
            " r.source_open, i.resolution_round"
            " FROM instances i JOIN rounds r USING (round_id)"
            " WHERE i.resolved = 0 ORDER BY i.round_id, i.slot"
        )
        return [
            Pending(
                int(r[0]), int(r[1]), str(r[2]), Instance(**json.loads(r[3])), int(r[4]), int(r[5]), int(r[6]), int(r[7])
            )
            for r in rows
        ]

    def save_resolution(
        self, round_id: int, slot: int, truth: Truth | None, void: bool, scored: bool = True
    ) -> None:
        with self.db:
            self.db.execute(
                "UPDATE instances SET truth = ?, void = ?, scored = ?, resolved = 1 WHERE round_id = ? AND slot = ?",
                (json.dumps(truth), int(void or truth is None), int(scored), round_id, slot),
            )

    def insider_coldkeys(self, round_id: int, through: int | None = None) -> frozenset[str]:
        """Coldkeys holding a host UID at any cutoff from round `round_id` to `through`:
        everyone whose forecasts an instance of that round can settle."""
        last = round_id if through is None else max(round_id, through)
        rows = self.db.execute(
            "SELECT DISTINCT coldkey FROM participants WHERE round_id BETWEEN ? AND ? AND coldkey != ''",
            (round_id, last),
        )
        return frozenset(str(r[0]) for r in rows)

    def instances_of(self, round_id: int) -> list[tuple[int, str, Instance]]:
        """(slot, family id, instance) of every instance filed for a round, in slot order."""
        rows = self.db.execute(
            "SELECT slot, family_id, instance FROM instances WHERE round_id = ? ORDER BY slot", (round_id,)
        )
        return [(int(r[0]), str(r[1]), Instance(**json.loads(r[2]))) for r in rows]

    def latest_opened_round(self) -> int | None:
        row = self.db.execute("SELECT MAX(round_id) FROM commitments WHERE slots IS NOT NULL").fetchone()
        return None if row[0] is None else int(row[0])

    # --- scoring inputs ------------------------------------------------------------------

    def records(self, since_round: int = 0) -> list[InstanceRecord]:
        rows = self.db.execute(
            "SELECT round_id, slot, family_id, key, kind, transform, resolution_round,"
            " persistence, b1, truth, void, resolved, scored FROM instances WHERE round_id >= ?"
            " ORDER BY round_id, slot",
            (since_round,),
        )
        return [
            InstanceRecord(
                round_id=int(r[0]),
                slot=int(r[1]),
                family_id=str(r[2]),
                key=str(r[3]),
                kind=SlotKind(r[4]),
                transform=str(r[5]),
                resolution_round=int(r[6]),
                persistence=None if r[7] is None else float(r[7]),
                b1=slot_from_json(json.loads(r[8])) if r[8] is not None else None,
                truth=_truth_from_json(json.loads(r[9])) if r[9] is not None else None,
                void=bool(r[10]),
                scored=bool(r[12]),
            )
            for r in rows
        ]

    def forecasts(self, since_round: int = 0) -> dict[tuple[int, str], tuple[Slot, ...] | None]:
        rows = self.db.execute(
            "SELECT round_id, hotkey, slots FROM commitments WHERE round_id >= ? AND slots IS NOT NULL",
            (since_round,),
        )
        return {
            (int(r[0]), str(r[1])): tuple(slot_from_json(s) for s in json.loads(r[2])) for r in rows
        }

    def participants(self, since_round: int = 0) -> dict[int, frozenset[str]]:
        out: dict[int, set[str]] = {}
        rows = self.db.execute(
            "SELECT round_id, hotkey FROM participants WHERE round_id >= ?", (since_round,)
        )
        for r in rows:
            out.setdefault(int(r[0]), set()).add(str(r[1]))
        return {k: frozenset(v) for k, v in out.items()}

    # --- per-round score tables ---------------------------------------------------------

    def round_final(self, round_id: int, max_attempts: int) -> bool:
        """Whether every input of round `round_id`'s score table is settled: the round is
        filed, every instance resolving by it is resolved, and every admitted commitment of
        it and earlier rounds is opened or out of attempts."""
        if not self.has_round(round_id):
            return False
        pending = self.db.execute(
            "SELECT 1 FROM instances WHERE round_id <= ? AND resolution_round <= ? AND resolved = 0 LIMIT 1",
            (round_id, round_id),
        ).fetchone()
        if pending is not None:
            return False
        sealed = self.db.execute(
            "SELECT 1 FROM commitments WHERE round_id <= ? AND admission = ? AND opening IS NULL"
            " AND attempts < ? LIMIT 1",
            (round_id, ADMITTED, max_attempts),
        ).fetchone()
        return sealed is None

    def last_scored_round(self) -> int | None:
        row = self.db.execute("SELECT MAX(round_id) FROM round_scores").fetchone()
        return None if row[0] is None else int(row[0])

    def save_round_score(self, round_id: int, sha256: str, table: str) -> None:
        with self.db:
            self.db.execute(
                "INSERT OR REPLACE INTO round_scores (round_id, sha256, score_table) VALUES (?, ?, ?)",
                (round_id, sha256, table),
            )

    def mark_published(self, round_id: int) -> None:
        with self.db:
            self.db.execute("UPDATE round_scores SET published = 1 WHERE round_id = ?", (round_id,))

    def round_scores(self) -> list[tuple[int, str, bool]]:
        rows = self.db.execute("SELECT round_id, sha256, published FROM round_scores ORDER BY round_id")
        return [(int(r[0]), str(r[1]), bool(r[2])) for r in rows]

    def round_score_table(self, round_id: int) -> dict[str, Any] | None:
        row = self.db.execute("SELECT score_table FROM round_scores WHERE round_id = ?", (round_id,)).fetchone()
        return None if row is None else dict(json.loads(row[0]))

    # --- weights -------------------------------------------------------------------------

    def last_weights_block(self) -> int | None:
        row = self.db.execute("SELECT MAX(block) FROM weights_log WHERE submitted = 1").fetchone()
        return None if row[0] is None else int(row[0])

    def log_weights(self, block: int, sha256: str, weights: Mapping[int, float], submitted: bool) -> None:
        with self.db:
            self.db.execute(
                "INSERT OR REPLACE INTO weights_log VALUES (?, ?, ?, ?)",
                (block, sha256, json.dumps({str(k): v for k, v in sorted(weights.items())}), int(submitted)),
            )
