"""Stand-ins for the host chain and drand, for tests and the simulator. No network.

`FakeBeacon` keeps drand's contract: a payload sealed to round n opens for anyone once
round n is published, never before, and a ciphertext that was never sealed does not open.
It stores plaintexts instead of doing pairing crypto, which is all the mechanism relies on.

`FakeHost` keeps the Commitments pallet's: one commitment per hotkey, overwritten by the
next, included in the block after it is sent, readable at any past block. It also tracks
registrations so UIDs and coldkeys can be read at a block, and records the weights set.
"""

from __future__ import annotations

import hashlib
import struct
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from ..admission import RawCommitment
from ..host import Submitted, sha256_field
from ..sealing import (
    SealingError,
    TimelockFailed,
    TimelockNotReady,
    drand_current_round,
)

# A real quicknet ciphertext is about 244 bytes longer than its plaintext; keep sizes honest.
TLE_OVERHEAD = 244
DEFAULT_MAX_SPACE = 3_100
MIN_COMMIT_SPACE = 100


@dataclass(frozen=True)
class BlockClock:
    """Block times on a chain that makes one block every `block_seconds`."""

    genesis_time: float
    block_seconds: float = 12.0

    def time_of(self, block: int) -> float:
        return self.genesis_time + block * self.block_seconds

    def block_at_or_after(self, timestamp: float) -> int:
        return max(0, -int(-(timestamp - self.genesis_time) // self.block_seconds))


class FakeBeacon:
    def __init__(self, now: Callable[[], float]) -> None:
        self._now = now
        self._sealed: dict[bytes, tuple[bytes, int]] = {}
        self._counter = 0

    def current_round(self) -> int:
        return drand_current_round(self._now())

    def seal(self, plaintext: bytes, reveal_round: int) -> bytes:
        if reveal_round <= self.current_round():
            raise SealingError(f"round {reveal_round} is already published")
        self._counter += 1
        # Randomised like real TLE: sealing the same bytes twice gives different ciphertexts.
        seed = hashlib.sha256(struct.pack("<QQ", self._counter, reveal_round) + plaintext).digest()
        size = len(plaintext) + TLE_OVERHEAD
        stream = b"".join(
            hashlib.sha256(seed + struct.pack("<I", i)).digest() for i in range(size // 32 + 1)
        )
        ciphertext = stream[:size]
        self._sealed[ciphertext] = (plaintext, reveal_round)
        return ciphertext

    def randomness(self, round_id: int) -> bytes | None:
        if round_id > self.current_round():
            return None
        return hashlib.sha256(b"fake-drand" + struct.pack("<Q", round_id)).digest()

    def open(self, encrypted: bytes, reveal_round: int) -> bytes:
        if reveal_round > self.current_round():
            raise TimelockNotReady(f"round {reveal_round} is not published yet")
        entry = self._sealed.get(encrypted)
        if entry is None or entry[1] != reveal_round:
            raise TimelockFailed("ciphertext does not open with this round's signature")
        return entry[0]


def field_bytes(entry: Any) -> int:
    """Roughly what a commitment field costs: its payload bytes plus the round number."""
    if isinstance(entry, dict):
        for value in entry.values():
            if isinstance(value, dict) and "encrypted" in value:
                return (len(str(value["encrypted"])) - 2) // 2 + 8
            if isinstance(value, str):
                return (len(value) - 2) // 2
    return 1


@dataclass
class Registration:
    hotkey: str
    uid: int
    coldkey: str
    since: int
    until: int | None = None


@dataclass
class FakeHost:
    netuid: int
    clock: BlockClock
    head_block: int = 0
    registrations: list[Registration] = field(default_factory=list[Registration])
    owner: str | None = None
    commit_reveal: bool = True
    max_space_bytes: int = DEFAULT_MAX_SPACE
    tempo: int = 360
    published: list[RawCommitment] = field(default_factory=list[RawCommitment])
    weights: list[tuple[int, dict[int, float], int]] = field(
        default_factory=list[tuple[int, dict[int, float], int]]
    )
    space: dict[tuple[str, int], int] = field(default_factory=dict[tuple[str, int], int])
    # Block of each hotkey's last weight set: the chain's LastUpdate.
    updated: dict[str, int] = field(default_factory=dict[str, int])
    log: list[tuple[int, str, str]] = field(default_factory=list[tuple[int, str, str]])

    def register(self, hotkey: str, uid: int, coldkey: str, block: int = 0) -> None:
        for reg in self.registrations:
            if reg.uid == uid and reg.until is None:
                reg.until = block
        self.registrations.append(Registration(hotkey, uid, coldkey, block))

    def _active(self, block: int) -> list[Registration]:
        return [
            r for r in self.registrations if r.since <= block and (r.until is None or block < r.until)
        ]

    def head(self) -> int:
        return self.head_block

    def finalized(self) -> int:
        return self.head_block

    def timestamp(self, block: int) -> float:
        return self.clock.time_of(block)

    def commitments(self, netuid: int, block: int) -> list[RawCommitment]:
        del netuid
        latest: dict[str, RawCommitment] = {}
        for raw in self.published:
            if raw.block <= block:
                latest[raw.hotkey] = raw
        return [latest[hk] for hk in sorted(latest)]

    def uids(self, netuid: int, block: int) -> dict[str, int]:
        del netuid
        return {r.hotkey: r.uid for r in self._active(block)}

    def coldkeys(self, hotkeys: Sequence[str], block: int) -> dict[str, str]:
        owners = {r.hotkey: r.coldkey for r in self._active(block)}
        return {hk: owners[hk] for hk in hotkeys if hk in owners}

    def owner_hotkey(self, netuid: int, block: int) -> str | None:
        del netuid, block
        return self.owner

    def registry_hash(self, netuid: int, block: int) -> str | None:
        if self.owner is None:
            return None
        for raw in self.commitments(netuid, block):
            if raw.hotkey == self.owner:
                return sha256_field(raw.fields)
        return None

    def _epoch(self, block: int) -> int:
        return block // (self.tempo + 1)

    def used_space(self, netuid: int, hotkey: str) -> int | None:
        del netuid
        return self.space.get((hotkey, self._epoch(self.head_block)), 0)

    def max_space(self) -> int | None:
        return self.max_space_bytes

    def commit_reveal_enabled(self, netuid: int) -> bool:
        del netuid
        return self.commit_reveal

    def submit_commitment(self, netuid: int, info: Mapping[str, Any], wallet: Any) -> Submitted:
        """`wallet` is the signing hotkey's address. Lands in the next block, like a real
        extrinsic, so a commit sent at the cutoff block misses the cutoff."""
        del netuid
        hotkey = str(wallet)
        block = self.head_block + 1
        if hotkey not in self.uids(self.netuid, block):
            return Submitted(False, "AccountNotAllowedCommit")
        fields = tuple(info["fields"])
        size = max(MIN_COMMIT_SPACE, sum(field_bytes(f) for f in fields))
        key = (hotkey, self._epoch(block))
        if self.space.get(key, 0) + size > self.max_space_bytes:
            return Submitted(False, "SpaceLimitExceeded")
        self.space[key] = self.space.get(key, 0) + size
        self.published.append(RawCommitment(hotkey, block, fields))
        self.log.append((block, hotkey, "commit"))
        return Submitted(True, f"included in block {block}")

    def set_weights(
        self, netuid: int, uids: Sequence[int], weights: Sequence[float], version_key: int, wallet: Any
    ) -> Submitted:
        del netuid
        if str(wallet) not in self.uids(self.netuid, self.head_block):
            return Submitted(False, "HotKeyNotRegisteredInSubNet")
        self.weights.append((self.head_block, dict(zip(uids, weights, strict=True)), version_key))
        self.updated[str(wallet)] = self.head_block
        return Submitted(True, "commit-reveal" if self.commit_reveal else "set")

    def last_update(self, netuid: int, hotkey: str) -> int | None:
        del netuid
        if hotkey not in self.uids(self.netuid, self.head_block):
            return None
        return self.updated.get(hotkey, 0)
