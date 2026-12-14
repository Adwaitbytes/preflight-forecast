"""The sealed payload, v1: a fixed little-endian layout (MECHANISM.md section 3.4).

    magic "PF" (2) | version u8 (1) | round u32 (4) | bind (8)        = 15 bytes
    then one slot per registry instance, in registry order:
      quantile slot: K x float32; all NaN = abstain
      prob slot:     u16, p = v / 65534; 0xFFFF = abstain

The payload names no instance: both sides derive the same slot layout from the registry
and the chain at the round's open block, so a payload whose length does not fit that
layout is refused whole. Decoding repairs what it safely can (sorting crossed quantiles
never raises pinball loss) and turns anything else hostile into an abstention.
"""

from __future__ import annotations

import hashlib
import math
import struct
from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum

MAGIC = b"PF"
VERSION = 1
HEADER = struct.Struct("<2sBI8s")
HEADER_BYTES = HEADER.size  # 15
BIND_BYTES = 8
PROB_SCALE = 65_534
PROB_ABSTAIN = 0xFFFF
PROB_FLOOR = 0.001
PROB_CEIL = 0.999
U32_MAX = 2**32 - 1
_F32_MAX = 3.4028234663852886e38


class SlotKind(StrEnum):
    QUANTILE = "quantile"
    PROB = "prob"


@dataclass(frozen=True)
class Quantiles:
    values: tuple[float, ...]


@dataclass(frozen=True)
class Prob:
    p: float


type Slot = Quantiles | Prob | None  # None is an abstention


@dataclass(frozen=True)
class Payload:
    round: int
    bind: bytes
    slots: tuple[Slot, ...]


class PayloadError(ValueError):
    """The bytes are not a v1 payload for this layout. The whole payload abstains."""


def bind_tag(public_key: bytes, netuid: int, round_id: int, registry_hash: bytes) -> bytes:
    """blake2b_64(hotkey_pubkey || u16 netuid || u32 round || registry_hash[:8]).

    The tag sits inside the authenticated ciphertext, so a replayed ciphertext still names
    the hotkey that sealed it and fails this check for anyone else.
    """
    if len(public_key) != 32:
        raise ValueError(f"a public key is 32 bytes, got {len(public_key)}")
    if len(registry_hash) < 8:
        raise ValueError("the registry hash needs at least 8 bytes")
    material = public_key + struct.pack("<HI", netuid, round_id) + registry_hash[:8]
    return hashlib.blake2b(material, digest_size=BIND_BYTES).digest()


def slot_bytes(kind: SlotKind, k: int) -> int:
    return 4 * k if kind is SlotKind.QUANTILE else 2


def payload_bytes(layout: Sequence[SlotKind], k: int) -> int:
    return HEADER_BYTES + sum(slot_bytes(kind, k) for kind in layout)


def encode(payload: Payload, layout: Sequence[SlotKind], k: int) -> bytes:
    """The miner's side. Strict: a forecast that cannot round-trip is a bug, not an abstain."""
    if len(payload.slots) != len(layout):
        raise PayloadError(f"{len(payload.slots)} slots for a layout of {len(layout)}")
    if not 0 <= payload.round <= U32_MAX:
        raise PayloadError(f"round {payload.round} does not fit in u32")
    if len(payload.bind) != BIND_BYTES:
        raise PayloadError(f"the bind tag is {BIND_BYTES} bytes, got {len(payload.bind)}")
    parts = [HEADER.pack(MAGIC, VERSION, payload.round, payload.bind)]
    for index, (kind, slot) in enumerate(zip(layout, payload.slots, strict=True)):
        if kind is SlotKind.QUANTILE:
            parts.append(_encode_quantiles(index, slot, k))
        else:
            parts.append(_encode_prob(index, slot))
    return b"".join(parts)


def _encode_quantiles(index: int, slot: Slot, k: int) -> bytes:
    if slot is None:
        return struct.pack(f"<{k}f", *([math.nan] * k))
    if not isinstance(slot, Quantiles):
        raise PayloadError(f"slot {index} is a quantile slot, got {type(slot).__name__}")
    if len(slot.values) != k:
        raise PayloadError(f"slot {index} needs {k} quantiles, got {len(slot.values)}")
    if not all(math.isfinite(v) and abs(v) <= _F32_MAX for v in slot.values):
        raise PayloadError(f"slot {index} holds a value float32 cannot carry")
    return struct.pack(f"<{k}f", *sorted(slot.values))


def _encode_prob(index: int, slot: Slot) -> bytes:
    if slot is None:
        return struct.pack("<H", PROB_ABSTAIN)
    if not isinstance(slot, Prob):
        raise PayloadError(f"slot {index} is a prob slot, got {type(slot).__name__}")
    if not (math.isfinite(slot.p) and 0.0 <= slot.p <= 1.0):
        raise PayloadError(f"slot {index} probability {slot.p} is outside [0, 1]")
    return struct.pack("<H", round(slot.p * PROB_SCALE))


def decode(raw: bytes, layout: Sequence[SlotKind], k: int) -> Payload:
    """The validator's side. Raises PayloadError only for the whole payload; a bad slot
    becomes an abstention and never takes the other slots with it."""
    expected = payload_bytes(layout, k)
    if len(raw) != expected:
        raise PayloadError(f"payload is {len(raw)} bytes, the layout needs {expected}")
    magic, version, round_id, bind = HEADER.unpack_from(raw, 0)
    if magic != MAGIC:
        raise PayloadError(f"bad magic {magic!r}")
    if version != VERSION:
        raise PayloadError(f"unknown payload version {version}")
    slots: list[Slot] = []
    offset = HEADER_BYTES
    for kind in layout:
        if kind is SlotKind.QUANTILE:
            values = struct.unpack_from(f"<{k}f", raw, offset)
            offset += 4 * k
            slots.append(_decode_quantiles(values))
        else:
            (value,) = struct.unpack_from("<H", raw, offset)
            offset += 2
            slots.append(_decode_prob(value))
    return Payload(round=round_id, bind=bind, slots=tuple(slots))


def _decode_quantiles(values: tuple[float, ...]) -> Quantiles | None:
    if not all(math.isfinite(v) for v in values):
        return None  # all NaN is the abstain marker; any other non-finite value is too
    return Quantiles(values=tuple(sorted(values)))


def _decode_prob(value: int) -> Prob | None:
    if value == PROB_ABSTAIN or value > PROB_SCALE:
        return None
    return Prob(p=min(max(value / PROB_SCALE, PROB_FLOOR), PROB_CEIL))
