"""The timelock half of sealing: round arithmetic, the on-chain field and the envelope."""

from __future__ import annotations

import struct

import pytest
from hypothesis import given
from hypothesis import strategies as st

from forecast import sealing
from forecast.drand import DrandTimelock
from forecast.sealing import (
    MAX_TIMELOCK_BYTES,
    PayloadTooLarge,
    SealingError,
    commitment_info,
    drand_current_round,
    drand_reveal_time,
    drand_round_at,
    scale_compact,
    timelock_envelope,
)


def test_constants_match_the_sdk() -> None:
    from bittensor import timelock

    assert sealing.QUICKNET_GENESIS == timelock.QUICKNET_GENESIS
    assert sealing.QUICKNET_PERIOD == timelock.QUICKNET_PERIOD


@given(st.floats(1_700_000_000, 2_200_000_000))
def test_round_arithmetic_matches_the_sdk(ts: float) -> None:
    from bittensor import timelock

    assert drand_round_at(ts) == timelock.round_at(ts)
    assert drand_current_round(ts) == timelock.current_round(ts)
    r = drand_round_at(ts)
    assert drand_reveal_time(r) == timelock.reveal_time(r).timestamp()
    # like the SDK, rounds are found at millisecond resolution
    assert drand_reveal_time(r) >= ts - 0.001 and ts > drand_reveal_time(r) - sealing.QUICKNET_PERIOD


@pytest.mark.parametrize(
    ("n", "encoded"),
    [(0, b"\x00"), (1, b"\x04"), (63, b"\xfc"), (64, b"\x01\x01"), (844, struct.pack("<H", 844 << 2 | 1)), (2**14, struct.pack("<I", 2**16 | 2))],
)
def test_scale_compact(n: int, encoded: bytes) -> None:
    assert scale_compact(n) == encoded


def test_commitment_info_has_the_pallet_shape() -> None:
    info = commitment_info(b"\x01\x02", 99)
    assert info == {"fields": [{"TimelockEncrypted": {"encrypted": "0x0102", "reveal_round": 99}}]}


def test_commitment_info_enforces_the_cap() -> None:
    commitment_info(b"x" * MAX_TIMELOCK_BYTES, 1)
    with pytest.raises(PayloadTooLarge):
        commitment_info(b"x" * (MAX_TIMELOCK_BYTES + 1), 1)
    with pytest.raises(SealingError):
        commitment_info(b"", 1)


def test_envelope_rebuilt_from_chain_fields_is_the_sdk_ciphertext() -> None:
    """MECHANISM.md 0.2: the validator can decrypt the on-chain fields itself."""
    from bittensor import timelock

    sealed = timelock.encrypt(b"p" * 375, reveal_in="1h")
    assert timelock_envelope(sealed.encrypted, sealed.reveal_round) == sealed.ciphertext


def test_drand_timelock_seals_inner_bytes_for_the_requested_round() -> None:
    lock = DrandTimelock()
    target = lock.current_round() + 1200
    inner = lock.seal(b"p" * 375, target)
    assert len(inner) == 375 + 244
    assert len(inner) <= MAX_TIMELOCK_BYTES
    assert inner.endswith(b"AES_GCM_")


def test_drand_timelock_refuses_a_past_round() -> None:
    lock = DrandTimelock()
    with pytest.raises(SealingError):
        lock.seal(b"x", lock.current_round() - 1)


def test_drand_timelock_reports_not_ready_before_the_round() -> None:
    lock = DrandTimelock()
    target = lock.current_round() + 1200
    inner = lock.seal(b"x", target)
    with pytest.raises(sealing.TimelockNotReady):
        lock.open(inner, target)


@pytest.mark.chain
def test_drand_timelock_opens_a_published_round() -> None:
    """Fetches a real drand signature: encrypt to a round a few seconds out, then open."""
    lock = DrandTimelock()
    target = lock.current_round() + 2
    inner = lock.seal(b"hello forecast", target)
    import time

    time.sleep(8)
    assert lock.open(inner, target) == b"hello forecast"
