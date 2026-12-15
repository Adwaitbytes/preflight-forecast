"""Sealing forecasts. Pure: nothing here reads or writes the chain or the network.

Two schemes live here. The subnet uses the second (MECHANISM.md section 3):

- Hash commit-reveal: before cutoff a miner publishes only a digest; after cutoff it
  reveals the salt and the payload. The digest binds the hotkey and round as well as the
  payload, so a commitment copied from another miner, or replayed from an earlier round,
  never verifies. It needs the miner to reveal, so a miner can withhold.
- drand timelock: the payload is encrypted to a future drand round and committed on chain
  as a `TimelockEncrypted` field. Nobody reveals anything; anyone opens it once the round
  is published. This module holds the round arithmetic, the on-chain field shape and the
  envelope rebuild; `forecast.drand` does the cryptography.
"""

from __future__ import annotations

import dataclasses
import hashlib
import hmac
import json
import math
import secrets
import struct
from dataclasses import dataclass
from typing import Any, Protocol, runtime_checkable

from pydantic import BaseModel, ValidationError

from .protocol import Commitment, ForecastPayload, Reveal

SALT_BYTES = 32
MAX_PAYLOAD_BYTES = 8 * 1024
# A reveal is the payload plus the salt, hotkey and round, and JSON framing around them.
MAX_REVEAL_BYTES = MAX_PAYLOAD_BYTES + 1024
# Versioned so a later change to the preimage layout cannot collide with v1 digests.
DOMAIN = b"preflight-forecast/commit/v1"


class SealingError(ValueError):
    """Base for every reason a commitment or reveal is refused."""


class PayloadTooLarge(SealingError):
    pass


class InvalidSalt(SealingError):
    pass


class NonCanonicalPayload(SealingError):
    """The payload holds a value JSON cannot carry exactly: NaN, infinity or an unknown type."""


class MalformedReveal(SealingError):
    pass


class IdentityMismatch(SealingError):
    """The reveal names a different hotkey or round than the commitment it answers."""


class CommitmentMismatch(SealingError):
    """The revealed salt and payload do not hash to the committed digest."""


def new_salt() -> bytes:
    return secrets.token_bytes(SALT_BYTES)


def canonical_json(payload: BaseModel | object) -> bytes:
    """Stable bytes for a pydantic model or a dataclass instance: sorted keys, no whitespace,
    ASCII only. Two parties holding equal payloads always produce equal bytes."""
    if isinstance(payload, BaseModel):
        data: Any = payload.model_dump(mode="python")
    elif dataclasses.is_dataclass(payload) and not isinstance(payload, type):
        data = dataclasses.asdict(payload)
    else:
        raise NonCanonicalPayload(f"cannot seal a {type(payload).__name__}")
    try:
        text = json.dumps(
            _plain(data), sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False
        )
    except ValueError as error:
        raise NonCanonicalPayload(str(error)) from error
    encoded = text.encode("ascii")
    if len(encoded) > MAX_PAYLOAD_BYTES:
        raise PayloadTooLarge(f"payload is {len(encoded)} bytes, the limit is {MAX_PAYLOAD_BYTES}")
    return encoded


def _plain(value: Any) -> Any:
    """Reduce to JSON types, refusing anything json.dumps would otherwise stringify loosely."""
    if value is None or isinstance(value, bool | int | str):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            raise NonCanonicalPayload(f"{value} has no exact JSON form")
        return value
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for key, item in value.items():
            if not isinstance(key, str):
                raise NonCanonicalPayload(f"object keys must be strings, got {type(key).__name__}")
            out[key] = _plain(item)
        return out
    if isinstance(value, list | tuple):
        return [_plain(item) for item in value]
    raise NonCanonicalPayload(f"{type(value).__name__} has no canonical JSON form")


def commitment_digest(*, salt: bytes, payload: bytes, hotkey: str, round_id: int) -> str:
    """sha256(domain ‖ salt ‖ payload ‖ hotkey ‖ round_id), hex.

    Variable-length fields carry a length prefix: without one, bytes could shift between
    the payload and the hotkey and two different preimages would hash alike.
    """
    if len(salt) != SALT_BYTES:
        raise InvalidSalt(f"salt must be {SALT_BYTES} bytes, got {len(salt)}")
    if len(payload) > MAX_PAYLOAD_BYTES:
        raise PayloadTooLarge(f"payload is {len(payload)} bytes, the limit is {MAX_PAYLOAD_BYTES}")
    if not 0 <= round_id < 2**64:
        raise SealingError(f"round_id {round_id} does not fit in 64 bits")
    key = hotkey.encode("utf-8")
    preimage = b"".join(
        (
            DOMAIN,
            salt,
            struct.pack(">I", len(payload)),
            payload,
            struct.pack(">H", len(key)),
            key,
            struct.pack(">Q", round_id),
        )
    )
    return hashlib.sha256(preimage).hexdigest()


@dataclass(frozen=True)
class Sealed:
    """The commitment to publish before cutoff and the reveal to keep until after it."""

    commitment: Commitment
    reveal: Reveal


def seal(
    payload: ForecastPayload,
    *,
    hotkey: str,
    round_id: int,
    block: int,
    salt: bytes | None = None,
) -> Sealed:
    salt = new_salt() if salt is None else salt
    digest = commitment_digest(
        salt=salt, payload=canonical_json(payload), hotkey=hotkey, round_id=round_id
    )
    try:
        commitment = Commitment(hotkey=hotkey, round_id=round_id, digest=digest, block=block)
        reveal = Reveal(hotkey=hotkey, round_id=round_id, salt=salt.hex(), payload=payload)
    except ValidationError as error:
        raise SealingError(str(error)) from error
    return Sealed(commitment=commitment, reveal=reveal)


def parse_reveal(raw: bytes) -> Reveal:
    """A reveal from the wire. The size check comes first so a huge body is never parsed."""
    if len(raw) > MAX_REVEAL_BYTES:
        raise PayloadTooLarge(f"reveal is {len(raw)} bytes, the limit is {MAX_REVEAL_BYTES}")
    try:
        return Reveal.model_validate_json(raw)
    except ValidationError as error:
        raise MalformedReveal(str(error)) from error


def verify_reveal(commitment: Commitment, reveal: Reveal) -> ForecastPayload:
    """The revealed payload, once it is proven to be what the commitment sealed."""
    if reveal.hotkey != commitment.hotkey or reveal.round_id != commitment.round_id:
        raise IdentityMismatch(
            f"reveal is for {reveal.hotkey} round {reveal.round_id}, "
            f"commitment is for {commitment.hotkey} round {commitment.round_id}"
        )
    digest = commitment_digest(
        salt=bytes.fromhex(reveal.salt),
        payload=canonical_json(reveal.payload),
        hotkey=reveal.hotkey,
        round_id=reveal.round_id,
    )
    if not hmac.compare_digest(digest, commitment.digest):
        raise CommitmentMismatch(f"reveal does not match commitment {commitment.digest[:12]}...")
    return reveal.payload


# --- drand timelock -------------------------------------------------------------------

# drand quicknet, the beacon bittensor.timelock and the chain both use: round 1 was
# published at genesis and a new round follows every period. Copied so that round
# arithmetic does not import bittensor; a test pins them to the SDK's values.
QUICKNET_GENESIS = 1_692_803_367
QUICKNET_PERIOD = 3
# MECHANISM.md S3: the chain's own cap is unverified (thought to be 1,024), so stay under it.
MAX_TIMELOCK_BYTES = 960


class TimelockNotReady(SealingError):
    """The drand round that opens this payload has not been published yet."""


class TimelockFailed(SealingError):
    """The ciphertext does not open: corrupt bytes, or a beacon signature that cannot be had."""


def drand_round_at(timestamp: float) -> int:
    """The first drand round published at or after `timestamp` (unix seconds)."""
    elapsed = timestamp - QUICKNET_GENESIS
    if elapsed <= 0:
        return 1
    return -(-int(elapsed * 1000) // (QUICKNET_PERIOD * 1000)) + 1


def drand_current_round(now: float) -> int:
    """The latest drand round published at `now` (unix seconds)."""
    return max(1, int((now - QUICKNET_GENESIS) // QUICKNET_PERIOD) + 1)


def drand_reveal_time(reveal_round: int) -> float:
    """When `reveal_round` is published, in unix seconds."""
    return float(QUICKNET_GENESIS + (reveal_round - 1) * QUICKNET_PERIOD)


def scale_compact(n: int) -> bytes:
    """SCALE compact encoding of a non-negative length."""
    if n < 0:
        raise SealingError(f"cannot encode a negative length {n}")
    if n < 1 << 6:
        return bytes([n << 2])
    if n < 1 << 14:
        return ((n << 2) | 1).to_bytes(2, "little")
    if n < 1 << 30:
        return ((n << 2) | 2).to_bytes(4, "little")
    body = n.to_bytes((n.bit_length() + 7) // 8, "little")
    return bytes([((len(body) - 4) << 2) | 3]) + body


def timelock_envelope(encrypted: bytes, reveal_round: int) -> bytes:
    """The portable ciphertext `bittensor.timelock.decrypt` takes, rebuilt from the two
    on-chain fields: SCALE_compact(len) + encrypted + u64_le(reveal_round). The validator
    decrypts this itself, so it never depends on the chain's own reveal."""
    if not 0 < reveal_round < 2**64:
        raise SealingError(f"reveal round {reveal_round} does not fit in u64")
    return scale_compact(len(encrypted)) + encrypted + struct.pack("<Q", reveal_round)


def commitment_info(encrypted: bytes, reveal_round: int) -> dict[str, Any]:
    """The `info` argument of `Commitments.set_commitment` for one sealed payload."""
    if not encrypted:
        raise SealingError("nothing to commit")
    if len(encrypted) > MAX_TIMELOCK_BYTES:
        raise PayloadTooLarge(
            f"sealed payload is {len(encrypted)} bytes, the limit is {MAX_TIMELOCK_BYTES}"
        )
    return {
        "fields": [
            {"TimelockEncrypted": {"encrypted": "0x" + encrypted.hex(), "reveal_round": reveal_round}}
        ]
    }


@runtime_checkable
class Beacon(Protocol):
    """drand's public randomness by round: None until the round is published."""

    def randomness(self, round_id: int) -> bytes | None: ...


class Timelock(Protocol):
    """drand timelock encryption. `forecast.drand.DrandTimelock` is the real one; tests and
    the simulator pass a fake whose clock they control."""

    def current_round(self) -> int: ...

    def seal(self, plaintext: bytes, reveal_round: int) -> bytes:
        """The inner ciphertext for a `TimelockEncrypted.encrypted` field."""
        ...

    def open(self, encrypted: bytes, reveal_round: int) -> bytes:
        """The plaintext, or TimelockNotReady before the round, TimelockFailed if corrupt."""
        ...
