from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import pytest

from forecast.chain import (
    DEFAULT_ENDPOINT,
    ENDPOINTS,
    ZERO_ACCOUNT,
    ChainReader,
    ChainReadError,
    resolve_endpoint,
)

from .keys import HOTKEY_A, HOTKEY_B

NETUID = 64


@dataclass
class FakeClient:
    """Storage keyed by (item name, params, block); a missing key raises so a test notices
    any read the reader should not have made."""

    storage: dict[tuple[str, tuple[Any, ...], int], Any] = field(default_factory=dict[tuple[str, tuple[Any, ...], int], Any])
    calls: list[tuple[str, tuple[Any, ...], int | None]] = field(default_factory=list[tuple[str, tuple[Any, ...], int | None]])

    def set(self, name: str, params: tuple[Any, ...], block: int, value: Any) -> None:
        self.storage[(name, params, block)] = value

    def query(self, item: Any, params: list[Any] | None = None, *, block: int | None = None) -> Any:
        pallet, name = item
        assert pallet == "SubtensorModule"
        key = tuple(params or [])
        self.calls.append((name, key, block))
        assert block is not None, "every read must be pinned to a block"
        return self.storage[(name, key, block)]


def seat(client: FakeClient, block: int, uid: int, hotkey: str, registered: int, seats: int = 4) -> None:
    client.set("SubnetworkN", (NETUID,), block, seats)
    client.set("Keys", (NETUID, uid), block, hotkey)
    client.set("BlockAtRegistration", (NETUID, uid), block, registered)


def test_burn_at_reads_the_given_block() -> None:
    client = FakeClient()
    client.set("Burn", (NETUID,), 100, 500_000)
    client.set("Burn", (NETUID,), 200, 750_000)
    reader = ChainReader(client)
    assert reader.burn_at(NETUID, 100) == 500_000
    assert reader.burn_at(NETUID, 200) == 750_000
    assert client.calls == [("Burn", (NETUID,), 100), ("Burn", (NETUID,), 200)]


def test_burn_accepts_a_balance_object() -> None:
    @dataclass
    class Balance:
        rao: int

    client = FakeClient()
    client.set("Burn", (NETUID,), 1, Balance(rao=42))
    assert ChainReader(client).burn_at(NETUID, 1) == 42


@pytest.mark.parametrize("bad", [None, "500000", 1.5, True])
def test_burn_rejects_non_integers(bad: Any) -> None:
    client = FakeClient()
    client.set("Burn", (NETUID,), 1, bad)
    with pytest.raises(ChainReadError):
        ChainReader(client).burn_at(NETUID, 1)


def test_incentive_is_normalised_from_u16() -> None:
    client = FakeClient()
    client.set("Incentive", (NETUID,), 5, [0, 65_535, 11_300])
    reader = ChainReader(client)
    assert reader.incentive_at(NETUID, 0, 5) == 0.0
    assert reader.incentive_at(NETUID, 1, 5) == 1.0
    assert reader.incentive_at(NETUID, 2, 5) == pytest.approx(11_300 / 65_535)
    assert reader.incentive_at(NETUID, 3, 5) is None
    assert reader.incentive_at(NETUID, -1, 5) is None


def test_emission_in_rao() -> None:
    client = FakeClient()
    client.set("Emission", (NETUID,), 5, [0, 110_394_602_139])
    reader = ChainReader(client)
    assert reader.emission_at(NETUID, 1, 5) == 110_394_602_139
    assert reader.emission_at(NETUID, 9, 5) is None


def test_vector_reads_reject_non_lists() -> None:
    client = FakeClient()
    client.set("Emission", (NETUID,), 5, None)
    with pytest.raises(ChainReadError):
        ChainReader(client).emission_at(NETUID, 0, 5)


def test_hotkey_at() -> None:
    client = FakeClient()
    seat(client, 10, 2, HOTKEY_A, 3)
    assert ChainReader(client).hotkey_at(NETUID, 2, 10) == HOTKEY_A


def test_hotkey_beyond_the_seat_count_is_none_without_reading_keys() -> None:
    client = FakeClient()
    client.set("SubnetworkN", (NETUID,), 10, 4)
    assert ChainReader(client).hotkey_at(NETUID, 4, 10) is None
    assert [name for name, _, _ in client.calls] == ["SubnetworkN"]


def test_zero_account_is_an_empty_seat() -> None:
    client = FakeClient()
    seat(client, 10, 2, ZERO_ACCOUNT, 0)
    assert ChainReader(client).hotkey_at(NETUID, 2, 10) is None


def test_hotkey_rejects_garbage() -> None:
    client = FakeClient()
    seat(client, 10, 2, HOTKEY_A, 0)
    client.set("Keys", (NETUID, 2), 10, 12345)
    with pytest.raises(ChainReadError):
        ChainReader(client).hotkey_at(NETUID, 2, 10)


def test_negative_block_is_refused() -> None:
    with pytest.raises(ValueError):
        ChainReader(FakeClient()).burn_at(NETUID, -1)


class TestPrunedBetween:
    def test_same_holder_is_not_pruned(self) -> None:
        client = FakeClient()
        seat(client, 100, 2, HOTKEY_A, 50)
        seat(client, 200, 2, HOTKEY_A, 50)
        assert ChainReader(client).pruned_between(NETUID, 2, 100, 200) is False

    def test_new_holder_is_pruned(self) -> None:
        client = FakeClient()
        seat(client, 100, 2, HOTKEY_A, 50)
        seat(client, 200, 2, HOTKEY_B, 150)
        assert ChainReader(client).pruned_between(NETUID, 2, 100, 200) is True

    def test_same_hotkey_re_registered_is_pruned(self) -> None:
        client = FakeClient()
        seat(client, 100, 2, HOTKEY_A, 50)
        seat(client, 200, 2, HOTKEY_A, 180)
        assert ChainReader(client).pruned_between(NETUID, 2, 100, 200) is True

    def test_seat_gone_is_pruned(self) -> None:
        client = FakeClient()
        seat(client, 100, 2, HOTKEY_A, 50)
        client.set("SubnetworkN", (NETUID,), 200, 0)
        assert ChainReader(client).pruned_between(NETUID, 2, 100, 200) is True

    def test_registration_at_the_start_block_counts_as_held(self) -> None:
        client = FakeClient()
        seat(client, 100, 2, HOTKEY_A, 100)
        seat(client, 200, 2, HOTKEY_A, 100)
        assert ChainReader(client).pruned_between(NETUID, 2, 100, 200) is False

    def test_empty_seat_at_start_has_no_answer(self) -> None:
        client = FakeClient()
        seat(client, 100, 2, ZERO_ACCOUNT, 0)
        with pytest.raises(ValueError, match="empty"):
            ChainReader(client).pruned_between(NETUID, 2, 100, 200)

    @pytest.mark.parametrize(("start", "end"), [(200, 200), (200, 100)])
    def test_window_must_move_forward(self, start: int, end: int) -> None:
        with pytest.raises(ValueError):
            ChainReader(FakeClient()).pruned_between(NETUID, 2, start, end)


@pytest.mark.parametrize(
    ("value", "endpoint"),
    [
        (None, DEFAULT_ENDPOINT),
        ("finney", ENDPOINTS["finney"]),
        ("ARCHIVE", ENDPOINTS["archive"]),
        ("ws://10.0.0.2:9944", "ws://10.0.0.2:9944"),
    ],
)
def test_resolve_endpoint(value: str | None, endpoint: str) -> None:
    assert resolve_endpoint(value) == endpoint


def test_resolve_endpoint_rejects_unknown() -> None:
    with pytest.raises(ValueError):
        resolve_endpoint("http://example.com")


@pytest.mark.chain
def test_archive_node_returns_known_history() -> None:
    """SN64 UID 2 values read from the archive node on 2026-12-15. History does not change,
    so these hold for as long as the archive serves the blocks."""
    from forecast.chain import connect

    client = connect("archive")
    reader = ChainReader(client)
    assert reader.burn_at(NETUID, 5_000_000) == 500_000
    assert reader.hotkey_at(NETUID, 2, 5_000_000) == HOTKEY_A
    assert reader.registered_at(NETUID, 2, 5_000_000) == 4_540_477
    assert reader.incentive_at(NETUID, 2, 5_000_000) == pytest.approx(11_300 / 65_535)
    assert reader.emission_at(NETUID, 2, 5_000_000) == 25_522_026_738
    assert reader.pruned_between(NETUID, 2, 4_600_000, 5_000_000) is False
    assert reader.hotkey_at(NETUID, 2, 9_700_000) == HOTKEY_B
    assert reader.pruned_between(NETUID, 2, 5_000_000, 9_700_000) is True
