from __future__ import annotations

import json
from dataclasses import dataclass

import pytest

from forecast.protocol import (
    Commitment,
    ForecastPayload,
    ProbabilityForecast,
    QuantileForecast,
    Reveal,
)
from forecast.sealing import (
    MAX_PAYLOAD_BYTES,
    MAX_REVEAL_BYTES,
    SALT_BYTES,
    CommitmentMismatch,
    IdentityMismatch,
    InvalidSalt,
    MalformedReveal,
    NonCanonicalPayload,
    PayloadTooLarge,
    SealingError,
    canonical_json,
    commitment_digest,
    new_salt,
    parse_reveal,
    seal,
    verify_reveal,
)

from .keys import HOTKEY_A, HOTKEY_B

SALT = bytes(range(32))
PAYLOAD = ForecastPayload(
    forecasts=(
        QuantileForecast(target_id="burn.sn64", values=(400_000.0, 500_000.0, 650_000.5)),
        ProbabilityForecast(target_id="pruned.sn64.uid2", probability=0.125),
    )
)


def test_canonical_json_is_sorted_compact_ascii() -> None:
    encoded = canonical_json(PAYLOAD)
    assert b" " not in encoded
    decoded = json.loads(encoded)
    assert list(decoded["forecasts"][0]) == sorted(decoded["forecasts"][0])
    assert encoded.decode("ascii")


def test_canonical_json_is_stable_across_a_round_trip() -> None:
    reparsed = ForecastPayload.model_validate_json(canonical_json(PAYLOAD))
    assert canonical_json(reparsed) == canonical_json(PAYLOAD)


def test_canonical_json_ignores_construction_order() -> None:
    a = ProbabilityForecast(target_id="x", probability=0.5)
    b = ProbabilityForecast.model_validate({"probability": 0.5, "target_id": "x", "kind": "binary"})
    assert canonical_json(a) == canonical_json(b)


@dataclass(frozen=True)
class Plain:
    name: str
    values: tuple[float, ...]


def test_canonical_json_accepts_dataclasses() -> None:
    assert canonical_json(Plain(name="é", values=(1.5, 2.0))) == b'{"name":"\\u00e9","values":[1.5,2.0]}'


@pytest.mark.parametrize("bad", [float("nan"), float("inf")])
def test_canonical_json_refuses_non_finite_floats(bad: float) -> None:
    with pytest.raises(NonCanonicalPayload):
        canonical_json(Plain(name="x", values=(bad,)))


def test_canonical_json_refuses_unsupported_values() -> None:
    with pytest.raises(NonCanonicalPayload):
        canonical_json({"not": "a model"})
    with pytest.raises(NonCanonicalPayload):
        canonical_json(Plain)  # the class, not an instance


def test_canonical_json_enforces_the_size_limit() -> None:
    with pytest.raises(PayloadTooLarge):
        canonical_json(Plain(name="x" * MAX_PAYLOAD_BYTES, values=()))


def test_digest_is_deterministic_and_hex() -> None:
    payload = canonical_json(PAYLOAD)
    first = commitment_digest(salt=SALT, payload=payload, hotkey=HOTKEY_A, round_id=3)
    again = commitment_digest(salt=SALT, payload=payload, hotkey=HOTKEY_A, round_id=3)
    assert first == again
    assert len(first) == 64
    assert int(first, 16) >= 0


def test_digest_binds_every_input() -> None:
    payload = canonical_json(PAYLOAD)
    base = commitment_digest(salt=SALT, payload=payload, hotkey=HOTKEY_A, round_id=3)
    variants = {
        commitment_digest(salt=bytes(32), payload=payload, hotkey=HOTKEY_A, round_id=3),
        commitment_digest(salt=SALT, payload=payload + b" ", hotkey=HOTKEY_A, round_id=3),
        commitment_digest(salt=SALT, payload=payload, hotkey=HOTKEY_B, round_id=3),
        commitment_digest(salt=SALT, payload=payload, hotkey=HOTKEY_A, round_id=4),
    }
    assert base not in variants
    assert len(variants) == 4


def test_digest_fields_cannot_shift_into_each_other() -> None:
    a = commitment_digest(salt=SALT, payload=b'{"a":1}5', hotkey="Fx", round_id=1)
    b = commitment_digest(salt=SALT, payload=b'{"a":1}', hotkey="5Fx", round_id=1)
    assert a != b


@pytest.mark.parametrize("size", [0, 16, 31, 33])
def test_digest_requires_a_32_byte_salt(size: int) -> None:
    with pytest.raises(InvalidSalt):
        commitment_digest(salt=bytes(size), payload=b"{}", hotkey=HOTKEY_A, round_id=1)


def test_digest_rejects_oversized_payload_and_round() -> None:
    with pytest.raises(PayloadTooLarge):
        commitment_digest(salt=SALT, payload=b"x" * (MAX_PAYLOAD_BYTES + 1), hotkey=HOTKEY_A, round_id=1)
    with pytest.raises(SealingError):
        commitment_digest(salt=SALT, payload=b"{}", hotkey=HOTKEY_A, round_id=2**64)


def test_new_salt_is_random_and_sized() -> None:
    assert len(new_salt()) == SALT_BYTES
    assert new_salt() != new_salt()


def test_seal_then_verify_returns_the_payload() -> None:
    sealed = seal(PAYLOAD, hotkey=HOTKEY_A, round_id=9, block=1000)
    assert sealed.commitment.block == 1000
    assert verify_reveal(sealed.commitment, sealed.reveal) == PAYLOAD


def test_reveal_survives_the_wire() -> None:
    sealed = seal(PAYLOAD, hotkey=HOTKEY_A, round_id=9, block=1000, salt=SALT)
    wire = sealed.reveal.model_dump_json().encode()
    assert verify_reveal(sealed.commitment, parse_reveal(wire)) == PAYLOAD


def test_tampered_payload_fails() -> None:
    sealed = seal(PAYLOAD, hotkey=HOTKEY_A, round_id=9, block=1000, salt=SALT)
    changed = ForecastPayload(forecasts=(ProbabilityForecast(target_id="pruned.sn64.uid2", probability=0.9),))
    with pytest.raises(CommitmentMismatch):
        verify_reveal(sealed.commitment, sealed.reveal.model_copy(update={"payload": changed}))


def test_wrong_salt_fails() -> None:
    sealed = seal(PAYLOAD, hotkey=HOTKEY_A, round_id=9, block=1000, salt=SALT)
    with pytest.raises(CommitmentMismatch):
        verify_reveal(sealed.commitment, sealed.reveal.model_copy(update={"salt": "00" * 32}))


def test_commitment_cannot_be_replayed_by_another_hotkey() -> None:
    """A copier republishes the victim's digest under its own hotkey, then copies the reveal."""
    victim = seal(PAYLOAD, hotkey=HOTKEY_A, round_id=9, block=1000, salt=SALT)
    stolen = Commitment(hotkey=HOTKEY_B, round_id=9, digest=victim.commitment.digest, block=1001)
    copied = victim.reveal.model_copy(update={"hotkey": HOTKEY_B})
    with pytest.raises(CommitmentMismatch):
        verify_reveal(stolen, copied)


def test_commitment_cannot_be_replayed_in_another_round() -> None:
    earlier = seal(PAYLOAD, hotkey=HOTKEY_A, round_id=9, block=1000, salt=SALT)
    replayed = earlier.commitment.model_copy(update={"round_id": 10})
    with pytest.raises(CommitmentMismatch):
        verify_reveal(replayed, earlier.reveal.model_copy(update={"round_id": 10}))


def test_reveal_for_another_identity_is_refused_before_hashing() -> None:
    sealed = seal(PAYLOAD, hotkey=HOTKEY_A, round_id=9, block=1000, salt=SALT)
    with pytest.raises(IdentityMismatch):
        verify_reveal(sealed.commitment, sealed.reveal.model_copy(update={"hotkey": HOTKEY_B}))
    with pytest.raises(IdentityMismatch):
        verify_reveal(sealed.commitment, sealed.reveal.model_copy(update={"round_id": 8}))


def test_seal_rejects_invalid_identity() -> None:
    with pytest.raises(SealingError):
        seal(PAYLOAD, hotkey="not-an-address", round_id=1, block=1, salt=SALT)
    with pytest.raises(InvalidSalt):
        seal(PAYLOAD, hotkey=HOTKEY_A, round_id=1, block=1, salt=b"short")


def test_parse_reveal_refuses_oversized_input_before_parsing() -> None:
    with pytest.raises(PayloadTooLarge):
        parse_reveal(b"{" * (MAX_REVEAL_BYTES + 1))


@pytest.mark.parametrize(
    "raw",
    [
        b"not json",
        b"{}",
        b'{"hotkey": "x", "round_id": 1, "salt": "00", "payload": {"forecasts": []}}',
    ],
)
def test_parse_reveal_refuses_malformed_input(raw: bytes) -> None:
    with pytest.raises(MalformedReveal):
        parse_reveal(raw)


def test_parse_reveal_refuses_coerced_types() -> None:
    good = seal(PAYLOAD, hotkey=HOTKEY_A, round_id=9, block=1, salt=SALT).reveal
    data = json.loads(good.model_dump_json())
    data["round_id"] = "9"
    with pytest.raises(MalformedReveal):
        parse_reveal(json.dumps(data).encode())


def test_a_payload_at_the_limit_still_fits_in_a_reveal() -> None:
    values = tuple(123_456_789.123456 + i for i in range(9))
    forecasts: list[QuantileForecast] = []
    while True:
        candidate = [*forecasts, QuantileForecast(target_id=f"t{len(forecasts):02d}", values=values)]
        try:
            canonical_json(ForecastPayload(forecasts=tuple(candidate)))
        except PayloadTooLarge:
            break
        forecasts = candidate
    payload = ForecastPayload(forecasts=tuple(forecasts))
    assert len(canonical_json(payload)) > MAX_PAYLOAD_BYTES - 300
    reveal = Reveal(hotkey=HOTKEY_A, round_id=2**64 - 1, salt=SALT.hex(), payload=payload)
    assert len(reveal.model_dump_json().encode()) <= MAX_REVEAL_BYTES
