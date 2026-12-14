from __future__ import annotations

from typing import Any

import pytest

from forecast import codec, ss58
from forecast.admission import (
    Admission,
    Opening,
    RawCommitment,
    Rejection,
    SealedCommitment,
    admit,
    open_commitment,
    timelock_field,
)
from forecast.codec import Payload, Prob, SlotKind
from forecast.sealing import commitment_info, drand_reveal_time, drand_round_at
from forecast.sim.fakes import FakeBeacon

from .keys import HOTKEY_A, HOTKEY_B

OPEN, CUTOFF = 1_000, 2_800
T_CUTOFF = 1_750_000_000.0
EMBARGO = 1_800 * 12.0
GOOD_ROUND = drand_round_at(T_CUTOFF + EMBARGO)


def fields(encrypted: bytes = b"\x01" * 40, reveal_round: int = GOOD_ROUND) -> tuple[Any, ...]:
    return tuple(commitment_info(encrypted, reveal_round)["fields"])


def run(
    commits: list[RawCommitment], registered: dict[str, int] | None = None, earlier: frozenset[str] = frozenset()
) -> Admission:
    return admit(
        commits,
        registered=registered if registered is not None else {HOTKEY_A: 1, HOTKEY_B: 2},
        open_block=OPEN,
        cutoff_block=CUTOFF,
        cutoff_time=T_CUTOFF,
        embargo_s=EMBARGO,
        earlier_digests=earlier,
    )


def test_a_well_formed_commitment_is_admitted() -> None:
    result = run([RawCommitment(HOTKEY_A, 2_000, fields())])
    assert set(result.admitted) == {HOTKEY_A} and not result.rejected
    assert result.admitted[HOTKEY_A].reveal_round == GOOD_ROUND


@pytest.mark.parametrize(
    ("raw", "why"),
    [
        (RawCommitment("5" + "x" * 47, 2_000, fields()), Rejection.S1_UNREGISTERED),
        (RawCommitment(HOTKEY_A, OPEN, fields()), Rejection.S2_OUTSIDE_WINDOW),
        (RawCommitment(HOTKEY_A, CUTOFF + 1, fields()), Rejection.S2_OUTSIDE_WINDOW),
        (RawCommitment(HOTKEY_A, 2_000, ()), Rejection.S3_MALFORMED),
        (RawCommitment(HOTKEY_A, 2_000, fields() * 2), Rejection.S3_MALFORMED),
        (RawCommitment(HOTKEY_A, 2_000, ({"Raw4": "0x01020304"},)), Rejection.S3_MALFORMED),
        (RawCommitment(HOTKEY_A, 2_000, ({"TimelockEncrypted": {"encrypted": "0x" + "00" * 961, "reveal_round": GOOD_ROUND}},)), Rejection.S3_MALFORMED),
        (RawCommitment(HOTKEY_A, 2_000, ({"TimelockEncrypted": {"encrypted": "zz", "reveal_round": GOOD_ROUND}},)), Rejection.S3_MALFORMED),
        (RawCommitment(HOTKEY_A, 2_000, ({"TimelockEncrypted": {"encrypted": "0x01", "reveal_round": True}},)), Rejection.S3_MALFORMED),
        (RawCommitment(HOTKEY_A, 2_000, fields(reveal_round=GOOD_ROUND - 250)), Rejection.S4_EARLY_REVEAL),
        (RawCommitment(HOTKEY_A, 2_000, fields(reveal_round=GOOD_ROUND + 1_250)), Rejection.S5_LATE_REVEAL),
    ],
)
def test_each_check_rejects_its_case(raw: RawCommitment, why: Rejection) -> None:
    result = run([raw], registered={HOTKEY_A: 1})
    assert result.rejected == {raw.hotkey: why}
    assert not result.admitted


def test_tolerances_are_inclusive_of_ten_minutes_early_and_an_hour_late() -> None:
    early = drand_round_at(T_CUTOFF + EMBARGO - 600)
    late = drand_round_at(T_CUTOFF + EMBARGO + 3_600) - 1
    assert drand_reveal_time(early) >= T_CUTOFF + EMBARGO - 600
    result = run([RawCommitment(HOTKEY_A, 2_000, fields(reveal_round=early)), RawCommitment(HOTKEY_B, 2_000, fields(b"\x02" * 40, late))])
    assert set(result.admitted) == {HOTKEY_A, HOTKEY_B}


def test_a_replayed_ciphertext_loses_to_the_original() -> None:
    result = run([RawCommitment(HOTKEY_A, 2_000, fields()), RawCommitment(HOTKEY_B, 2_001, fields())])
    assert set(result.admitted) == {HOTKEY_A}
    assert result.rejected == {HOTKEY_B: Rejection.S6_DUPLICATE}


def test_identical_ciphertexts_in_the_same_block_are_both_void() -> None:
    result = run([RawCommitment(HOTKEY_A, 2_000, fields()), RawCommitment(HOTKEY_B, 2_000, fields())])
    assert not result.admitted
    assert set(result.rejected.values()) == {Rejection.S6_DUPLICATE}


def test_a_ciphertext_admitted_in_an_earlier_round_is_void() -> None:
    sealed = SealedCommitment(HOTKEY_A, 0, b"\x01" * 40, GOOD_ROUND)
    result = run([RawCommitment(HOTKEY_A, 2_000, fields())], earlier=frozenset({sealed.digest}))
    assert result.rejected == {HOTKEY_A: Rejection.S6_DUPLICATE}


def test_timelock_field_accepts_bytes_and_byte_lists() -> None:
    assert timelock_field(({"TimelockEncrypted": {"encrypted": b"\x05", "reveal_round": 3}},)) == (b"\x05", 3)
    assert timelock_field(({"TimelockEncrypted": {"encrypted": [5, 6], "reveal_round": 3}},)) == (b"\x05\x06", 3)
    assert timelock_field(("ResetBondsFlag",)) is None


# --- opening: V1 and V2 ---------------------------------------------------------------------

LAYOUT = [SlotKind.PROB]
REGISTRY_HASH = bytes(range(32))
NETUID = 7


class Clock:
    now = 0.0


def sealed_for(beacon: FakeBeacon, hotkey: str, round_id: int, payload_round: int | None = None, bind_hotkey: str | None = None) -> SealedCommitment:
    bind = codec.bind_tag(ss58.decode(bind_hotkey or hotkey), NETUID, round_id, REGISTRY_HASH)
    raw = codec.encode(Payload(round=payload_round if payload_round is not None else round_id, bind=bind, slots=(Prob(0.3),)), LAYOUT, 5)
    target = beacon.current_round() + 10
    return SealedCommitment(hotkey, 2_000, beacon.seal(raw, target), target)


def opened(beacon: FakeBeacon, sealed: SealedCommitment, round_id: int = 4) -> Opening:
    return open_commitment(
        sealed, round_id=round_id, netuid=NETUID, registry_hash=REGISTRY_HASH, layout=LAYOUT, k=5, timelock=beacon
    ).status


def test_opening_follows_the_beacon_and_checks_round_and_binding() -> None:
    clock = Clock()
    clock.now = 1_750_000_000.0
    beacon = FakeBeacon(now=lambda: clock.now)
    good = sealed_for(beacon, HOTKEY_A, 4)
    wrong_round = sealed_for(beacon, HOTKEY_A, 4, payload_round=3)
    stolen = sealed_for(beacon, HOTKEY_B, 4, bind_hotkey=HOTKEY_A)  # A's payload under B's name
    assert opened(beacon, good) is Opening.NOT_READY
    clock.now += 60
    assert opened(beacon, good) is Opening.OK
    assert opened(beacon, wrong_round) is Opening.V1_WRONG_ROUND
    assert opened(beacon, stolen) is Opening.V2_WRONG_BINDING
    assert opened(beacon, SealedCommitment(HOTKEY_A, 1, b"junk", good.reveal_round)) is Opening.UNDECRYPTABLE


def test_a_payload_for_another_layout_is_unparseable() -> None:
    clock = Clock()
    clock.now = 1_750_000_000.0
    beacon = FakeBeacon(now=lambda: clock.now)
    sealed = sealed_for(beacon, HOTKEY_A, 4)
    clock.now += 60
    status = open_commitment(
        sealed, round_id=4, netuid=NETUID, registry_hash=REGISTRY_HASH, layout=[SlotKind.QUANTILE], k=5, timelock=beacon
    ).status
    assert status is Opening.UNPARSEABLE
