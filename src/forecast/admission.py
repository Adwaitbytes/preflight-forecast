"""Which commitments count for a round, and which opened payloads are genuine.

Pure functions over what the validator read at the cutoff block (MECHANISM.md 3.2, 3.3):

    S1  the hotkey holds a UID at C_r
    S2  C_{r-1} < commitment.block <= C_r
    S3  exactly one TimelockEncrypted field, at most 960 bytes
    S4  reveal_time(reveal_round) >= t_C + E - 600 s
    S5  reveal_time(reveal_round) <= t_C + E + 3600 s
    S6  its bytes are not a copy of an earlier admissible commitment
    V1  the opened payload names round r
    V2  its bind tag is this hotkey's, for this netuid, round and registry

Anything that fails is an abstention on every slot for that miner alone.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from . import codec, ss58
from .codec import Payload, SlotKind
from .sealing import (
    MAX_TIMELOCK_BYTES,
    Timelock,
    TimelockFailed,
    TimelockNotReady,
    drand_reveal_time,
)

EARLY_TOLERANCE_S = 600.0
LATE_TOLERANCE_S = 3600.0


class Rejection(StrEnum):
    S1_UNREGISTERED = "S1 not registered at cutoff"
    S2_OUTSIDE_WINDOW = "S2 committed outside the round window"
    S3_MALFORMED = "S3 not exactly one timelock field within the size cap"
    S4_EARLY_REVEAL = "S4 opens before the embargo ends"
    S5_LATE_REVEAL = "S5 opens too long after the embargo"
    S6_DUPLICATE = "S6 ciphertext copies an earlier commitment"


class Opening(StrEnum):
    OK = "ok"
    NOT_READY = "not ready"
    UNDECRYPTABLE = "undecryptable"
    UNPARSEABLE = "unparseable"
    V1_WRONG_ROUND = "V1 wrong round"
    V2_WRONG_BINDING = "V2 bound to another hotkey, round or registry"


@dataclass(frozen=True)
class RawCommitment:
    """One CommitmentOf entry as read at the cutoff: the decoded `info.fields`."""

    hotkey: str
    block: int
    fields: tuple[Any, ...]


@dataclass(frozen=True)
class SealedCommitment:
    hotkey: str
    block: int
    encrypted: bytes
    reveal_round: int

    @property
    def digest(self) -> str:
        return hashlib.sha256(self.encrypted).hexdigest()


@dataclass(frozen=True)
class Admission:
    admitted: dict[str, SealedCommitment]
    rejected: dict[str, Rejection]


def _hex_bytes(value: Any) -> bytes | None:
    if isinstance(value, bytes | bytearray):
        return bytes(value)
    if isinstance(value, str):
        try:
            return bytes.fromhex(value.removeprefix("0x"))
        except ValueError:
            return None
    if isinstance(value, list | tuple) and all(isinstance(b, int) for b in value):
        try:
            return bytes(value)
        except ValueError:
            return None
    return None


def timelock_field(fields: Sequence[Any]) -> tuple[bytes, int] | None:
    """(encrypted, reveal_round) when the fields are exactly one well-formed
    TimelockEncrypted variant within the size cap (S3), otherwise None."""
    if len(fields) != 1:
        return None
    entry = fields[0]
    if not isinstance(entry, dict) or len(entry) != 1:
        return None
    variant, value = next(iter(entry.items()))
    if variant != "TimelockEncrypted" or not isinstance(value, dict):
        return None
    encrypted = _hex_bytes(value.get("encrypted"))
    reveal_round = value.get("reveal_round")
    if encrypted is None or not encrypted or len(encrypted) > MAX_TIMELOCK_BYTES:
        return None
    if isinstance(reveal_round, bool) or not isinstance(reveal_round, int) or reveal_round <= 0:
        return None
    return encrypted, reveal_round


def admit(
    commitments: Iterable[RawCommitment],
    *,
    registered: Mapping[str, int],
    open_block: int,
    cutoff_block: int,
    cutoff_time: float,
    embargo_s: float,
    earlier_digests: frozenset[str] = frozenset(),
) -> Admission:
    """Checks S1 to S6 on a snapshot taken at the cutoff block."""
    admitted: dict[str, SealedCommitment] = {}
    rejected: dict[str, Rejection] = {}
    earliest = cutoff_time + embargo_s - EARLY_TOLERANCE_S
    latest = cutoff_time + embargo_s + LATE_TOLERANCE_S
    candidates: list[SealedCommitment] = []
    for raw in sorted(commitments, key=lambda c: c.hotkey):
        if raw.hotkey not in registered:
            rejected[raw.hotkey] = Rejection.S1_UNREGISTERED
            continue
        if not open_block < raw.block <= cutoff_block:
            rejected[raw.hotkey] = Rejection.S2_OUTSIDE_WINDOW
            continue
        field = timelock_field(raw.fields)
        if field is None:
            rejected[raw.hotkey] = Rejection.S3_MALFORMED
            continue
        encrypted, reveal_round = field
        opens = drand_reveal_time(reveal_round)
        if opens < earliest:
            rejected[raw.hotkey] = Rejection.S4_EARLY_REVEAL
            continue
        if opens > latest:
            rejected[raw.hotkey] = Rejection.S5_LATE_REVEAL
            continue
        candidates.append(SealedCommitment(raw.hotkey, raw.block, encrypted, reveal_round))

    by_digest: dict[str, list[SealedCommitment]] = {}
    for sealed in candidates:
        by_digest.setdefault(sealed.digest, []).append(sealed)
    for digest, group in by_digest.items():
        if digest in earlier_digests:
            for sealed in group:
                rejected[sealed.hotkey] = Rejection.S6_DUPLICATE
            continue
        first = min(s.block for s in group)
        originals = [s for s in group if s.block == first]
        for sealed in group:
            # Two at the same block cannot tell who copied whom, so neither keeps it.
            if sealed.block == first and len(originals) == 1:
                admitted[sealed.hotkey] = sealed
            else:
                rejected[sealed.hotkey] = Rejection.S6_DUPLICATE
    return Admission(admitted=admitted, rejected=rejected)


@dataclass(frozen=True)
class Opened:
    status: Opening
    payload: Payload | None = None
    detail: str = ""


def open_commitment(
    sealed: SealedCommitment,
    *,
    round_id: int,
    netuid: int,
    registry_hash: bytes,
    layout: Sequence[SlotKind],
    k: int,
    timelock: Timelock,
    public_key: Callable[[str], bytes] = ss58.decode,
) -> Opened:
    """Decrypt locally, parse, and check V1 and V2."""
    try:
        plaintext = timelock.open(sealed.encrypted, sealed.reveal_round)
    except TimelockNotReady as error:
        return Opened(Opening.NOT_READY, detail=str(error))
    except TimelockFailed as error:
        return Opened(Opening.UNDECRYPTABLE, detail=str(error))
    try:
        payload = codec.decode(plaintext, layout, k)
    except codec.PayloadError as error:
        return Opened(Opening.UNPARSEABLE, detail=str(error))
    if payload.round != round_id:
        return Opened(Opening.V1_WRONG_ROUND, detail=f"payload names round {payload.round}")
    expected = codec.bind_tag(public_key(sealed.hotkey), netuid, round_id, registry_hash)
    if payload.bind != expected:
        return Opened(Opening.V2_WRONG_BINDING)
    return Opened(Opening.OK, payload=payload)
