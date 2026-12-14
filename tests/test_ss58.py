from __future__ import annotations

import pytest
from hypothesis import given
from hypothesis import strategies as st

from forecast import ss58

from .keys import HOTKEY_B

# HOTKEY_B decoded by bittensor.sp_core.ss58_decode
HOTKEY_B_PUBLIC = bytes.fromhex("94e79143e7312f426af7b964cae13b459dbcb8ac56ad61f3a090f51affb54263")


def test_decodes_a_real_hotkey_like_the_sdk() -> None:
    assert ss58.decode(HOTKEY_B) == HOTKEY_B_PUBLIC


def test_encodes_back_to_the_same_address() -> None:
    assert ss58.encode(HOTKEY_B_PUBLIC) == HOTKEY_B


def test_zero_key_is_the_known_zero_account() -> None:
    assert ss58.encode(bytes(32)) == "5C4hrfjw9DjXZTzV3MwzrrAr9P1MJhSrvWGWqi1eSuyUpnhM"


@given(st.binary(min_size=32, max_size=32))
def test_round_trips_any_key(key: bytes) -> None:
    assert ss58.decode(ss58.encode(key)) == key


@pytest.mark.parametrize(
    "bad",
    [
        HOTKEY_B[:-1] + ("A" if HOTKEY_B[-1] != "A" else "B"),  # checksum
        "0" + HOTKEY_B[1:],  # not base58
        "5C4hrfjw",  # too short
    ],
)
def test_rejects_malformed_addresses(bad: str) -> None:
    with pytest.raises(ss58.SS58Error):
        ss58.decode(bad)


def test_rejects_wrong_key_length() -> None:
    with pytest.raises(ss58.SS58Error):
        ss58.encode(bytes(31))
