"""The real `Timelock`: bittensor's drand quicknet encryption.

Encryption is local. Opening fetches the round signature from the drand HTTP API, and
AES-GCM authentication means a wrong signature cannot produce a plaintext, so every
validator either gets the same bytes or none.
"""

from __future__ import annotations

import time

from .sealing import (
    SealingError,
    TimelockFailed,
    TimelockNotReady,
    drand_current_round,
    timelock_envelope,
)


class DrandTimelock:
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
