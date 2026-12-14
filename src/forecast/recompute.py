"""Rebuild one round's score table from public host data plus a snapshot set.

The audit path of MECHANISM.md section 5.8. A fresh, in-memory validator files every
round from the first one the snapshot set's owner filed, reading the host chain (uids,
coldkeys, owner and commitments at each cutoff) and the snapshot set alone for the source
(no live source node, no archive), opens the sealed forecasts through drand, resolves
every instance, and scores the round. The table's SHA-256 is what the validator stored,
logged and committed for that round; a different hash means different inputs or code.
"""

from __future__ import annotations

from dataclasses import dataclass

from .engine import ScoreTable
from .host import HostChain
from .registry import LoadedRegistry
from .sealing import Timelock
from .snapshots import SnapshotSet, SnapshotSource
from .store import Store
from .validator import MAX_OPEN_ATTEMPTS, Validator, ValidatorConfig

# Far past any block a snapshot set holds: everything a replay can resolve, it resolves.
REPLAY_FINAL_HEAD = 2**62


@dataclass(frozen=True)
class Recomputed:
    round_id: int
    table: ScoreTable
    rounds_filed: int
    instances: int

    @property
    def sha256(self) -> str:
        return self.table.sha256


def recompute_round(
    loaded: LoadedRegistry,
    netuid: int,
    *,
    host: HostChain,
    snapshots: SnapshotSet,
    timelock: Timelock,
    round_id: int,
    first_round: int,
) -> Recomputed:
    if not 1 <= first_round <= round_id:
        raise ValueError(f"first round {first_round} must be between 1 and round {round_id}")
    store = Store(":memory:")
    validator = Validator(
        ValidatorConfig(netuid=netuid, loaded=loaded, dry_run=True, commit_score_hash=False),
        host=host,
        source=SnapshotSource(None, snapshots),
        timelock=timelock,
        store=store,
    )
    for r in range(first_round, round_id + 1):
        validator.file_round(r)
    for _ in range(MAX_OPEN_ATTEMPTS):
        validator.open_ready()
    validator.resolve_ready(final_head=REPLAY_FINAL_HEAD)
    if not store.round_final(round_id, MAX_OPEN_ATTEMPTS):
        raise RuntimeError(f"round {round_id} still has unsettled inputs after the replay")
    instances = len(store.records(first_round))
    return Recomputed(round_id, validator.round_table(round_id), round_id - first_round + 1, instances)
