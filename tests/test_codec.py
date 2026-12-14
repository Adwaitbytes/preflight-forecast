from __future__ import annotations

import math
import struct
from collections.abc import Callable

import pytest
from hypothesis import given
from hypothesis import strategies as st

from forecast import codec
from forecast.codec import Payload, Prob, Quantiles, SlotKind

K = 5
LAYOUT = [SlotKind.QUANTILE, SlotKind.QUANTILE, SlotKind.PROB, SlotKind.PROB]
BIND = bytes(range(8))


def test_header_is_fifteen_bytes_and_layout_sizes_add_up() -> None:
    assert codec.HEADER_BYTES == 15
    assert codec.payload_bytes(LAYOUT, K) == 15 + 2 * 20 + 2 * 2


def test_round_trip_keeps_values_to_float32() -> None:
    payload = Payload(
        round=42,
        bind=BIND,
        slots=(Quantiles((1.0, 2.0, 3.0, 4.0, 5.0)), None, Prob(0.25), None),
    )
    raw = codec.encode(payload, LAYOUT, K)
    back = codec.decode(raw, LAYOUT, K)
    assert back.round == 42 and back.bind == BIND
    assert back.slots[0] == Quantiles((1.0, 2.0, 3.0, 4.0, 5.0))
    assert back.slots[1] is None and back.slots[3] is None
    assert isinstance(back.slots[2], Prob) and abs(back.slots[2].p - 0.25) < 1e-4


def test_spec_layout_bytes() -> None:
    raw = codec.encode(Payload(round=7, bind=BIND, slots=(None, None, Prob(1.0), None)), LAYOUT, K)
    assert raw[:2] == b"PF" and raw[2] == 1
    assert struct.unpack_from("<I", raw, 3)[0] == 7
    assert raw[7:15] == BIND
    prob_offset = 15 + 40
    assert struct.unpack_from("<H", raw, prob_offset)[0] == 65_534
    assert struct.unpack_from("<H", raw, prob_offset + 2)[0] == 0xFFFF


def test_decoding_sorts_crossed_quantiles() -> None:
    raw = bytearray(codec.encode(Payload(round=1, bind=BIND, slots=(None,) * 4), LAYOUT, K))
    struct.pack_into("<5f", raw, 15, 5.0, 1.0, 3.0, 2.0, 4.0)
    slot = codec.decode(bytes(raw), LAYOUT, K).slots[0]
    assert slot == Quantiles((1.0, 2.0, 3.0, 4.0, 5.0))


def test_any_non_finite_quantile_abstains_only_that_slot() -> None:
    raw = bytearray(
        codec.encode(Payload(round=1, bind=BIND, slots=(Quantiles((1.0,) * 5),) * 2 + (None, None)), LAYOUT, K)
    )
    struct.pack_into("<f", raw, 15 + 8, math.inf)
    slots = codec.decode(bytes(raw), LAYOUT, K).slots
    assert slots[0] is None and slots[1] == Quantiles((1.0,) * 5)


def test_probabilities_are_clipped_on_decode() -> None:
    raw = codec.encode(Payload(round=1, bind=BIND, slots=(None, None, Prob(0.0), Prob(1.0))), LAYOUT, K)
    slots = codec.decode(raw, LAYOUT, K).slots
    assert slots[2] == Prob(codec.PROB_FLOOR) and slots[3] == Prob(codec.PROB_CEIL)


def _short(raw: bytes) -> bytes:
    return raw[:-1]


def _long(raw: bytes) -> bytes:
    return raw + b"\0"


def _bad_magic(raw: bytes) -> bytes:
    return b"XX" + raw[2:]


def _bad_version(raw: bytes) -> bytes:
    return raw[:2] + b"\x02" + raw[3:]


@pytest.mark.parametrize("mutate", [_short, _long, _bad_magic, _bad_version])
def test_whole_payload_refused_when_the_frame_is_wrong(mutate: Callable[[bytes], bytes]) -> None:
    raw = codec.encode(Payload(round=1, bind=BIND, slots=(None,) * 4), LAYOUT, K)
    with pytest.raises(codec.PayloadError):
        codec.decode(mutate(raw), LAYOUT, K)


@pytest.mark.parametrize(
    "slots",
    [
        (Prob(0.5), None, None, None),  # prob in a quantile slot
        (Quantiles((1.0,) * 4), None, None, None),  # wrong K
        (Quantiles((1.0, 2.0, 3.0, 4.0, math.nan)), None, None, None),
        (Quantiles((1e39,) * 5), None, None, None),  # overflows float32
        (None, None, Prob(1.5), None),
        (None, None, Quantiles((1.0,) * 5), None),
        (None,) * 3,
    ],
)
def test_encoder_is_strict(slots: tuple[codec.Slot, ...]) -> None:
    with pytest.raises(codec.PayloadError):
        codec.encode(Payload(round=1, bind=BIND, slots=slots), LAYOUT, K)


def test_bind_tag_changes_with_every_input() -> None:
    key = bytes(32)
    other_key = bytes([1]) + bytes(31)
    registry = bytes(range(32))
    tag = codec.bind_tag(key, 5, 9, registry)
    assert len(tag) == 8
    assert tag != codec.bind_tag(other_key, 5, 9, registry)
    assert tag != codec.bind_tag(key, 6, 9, registry)
    assert tag != codec.bind_tag(key, 5, 10, registry)
    assert tag != codec.bind_tag(key, 5, 9, bytes(32))
    # only the first 8 registry bytes are bound
    assert tag == codec.bind_tag(key, 5, 9, registry[:8] + bytes(24))


@given(
    st.integers(0, 2**32 - 1),
    st.lists(st.floats(-1e30, 1e30, allow_nan=False), min_size=5, max_size=5),
    st.floats(0.0, 1.0),
)
def test_round_trip_property(round_id: int, values: list[float], p: float) -> None:
    payload = Payload(round=round_id, bind=BIND, slots=(Quantiles(tuple(values)), None, Prob(p), None))
    back = codec.decode(codec.encode(payload, LAYOUT, K), LAYOUT, K)
    assert back.round == round_id
    q = back.slots[0]
    assert isinstance(q, Quantiles)
    assert list(q.values) == sorted(q.values)
    for got, want in zip(q.values, sorted(values), strict=True):
        assert got == pytest.approx(want, rel=1e-6, abs=1e-38)
