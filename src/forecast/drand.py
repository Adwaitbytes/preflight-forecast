"""The real `Timelock`: bittensor's drand quicknet encryption.

Encryption is local. Opening fetches the round signature from the drand HTTP API, and
AES-GCM authentication means a wrong signature cannot produce a plaintext, so every
validator either gets the same bytes or none.
"""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.request

from .sealing import (
    SealingError,
    TimelockFailed,
    TimelockNotReady,
    drand_current_round,
    timelock_envelope,
)

QUICKNET_CHAIN = "52db9ba70e0cc0f6eaf7803dd07447a1f5477735fd3f661792ba94600c84e971"
RELAYS = ("https://api.drand.sh", "https://drand.cloudflare.com")


class DrandTimelock:
    def __init__(self) -> None:
        self._randomness: dict[int, bytes] = {}

    def randomness(self, round_id: int) -> bytes | None:
        """The quicknet randomness of a published round, from the public relays; None
        until it is published or while no relay answers (the caller waits)."""
        if round_id in self._randomness:
            return self._randomness[round_id]
        if round_id > self.current_round():
            return None
        for relay in RELAYS:
            url = f"{relay}/{QUICKNET_CHAIN}/public/{round_id}"
            try:
                with urllib.request.urlopen(url, timeout=10) as response:
                    body = json.loads(response.read())
            except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError):
                continue
            if int(body.get("round", -1)) == round_id and isinstance(body.get("randomness"), str):
                value = bytes.fromhex(body["randomness"])
                self._randomness[round_id] = value
                return value
        return None

    def current_round(self) -> int:
        return drand_current_round(time.time())

    def seal(self, plaintext: bytes, reveal_round: int) -> bytes:
        from bittensor import timelock

        try:
            sealed = timelock.encrypt(plaintext, reveal_round=reveal_round)
        except timelock.TimelockError as error:
            raise SealingError(str(error)) from error
        if sealed.reveal_round != reveal_round:
            raise SealingError(f"asked for round {reveal_round}, sealed to {sealed.reveal_round}")
        return sealed.encrypted

    def open(self, encrypted: bytes, reveal_round: int) -> bytes:
        from bittensor import timelock

        try:
            return timelock.decrypt(timelock_envelope(encrypted, reveal_round))
        except timelock.TimelockNotReady as error:
            raise TimelockNotReady(str(error)) from error
        except timelock.TimelockError as error:
            raise TimelockFailed(str(error)) from error
