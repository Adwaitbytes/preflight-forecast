from __future__ import annotations

import pytest
from hypothesis import given
from hypothesis import strategies as st

from forecast.rounds import RoundSchedule

S = RoundSchedule(genesis=1_000, delta=1_800)


def test_cutoff_and_open_follow_the_spec() -> None:
    assert S.cutoff(0) == 1_000
    assert S.cutoff(3) == 1_000 + 3 * 1_800
    assert S.open(3) == S.cutoff(2)
    with pytest.raises(ValueError):
        S.open(0)


def test_window_is_open_after_previous_cutoff_and_closed_at_cutoff() -> None:
    assert S.round_for_block(1_000) is None
    assert S.round_for_block(1_001) == 1
    assert S.round_for_block(S.cutoff(1)) == 1
    assert S.round_for_block(S.cutoff(1) + 1) == 2


@given(st.integers(1_001, 10**8))
def test_every_block_after_genesis_lies_in_its_round_window(block: int) -> None:
    r = S.round_for_block(block)
    assert r is not None
    assert S.open(r) < block <= S.cutoff(r)


def test_last_closed() -> None:
    assert S.last_closed(S.cutoff(1) - 1) is None
    assert S.last_closed(S.cutoff(1)) == 1
    assert S.last_closed(S.cutoff(4) + 5) == 4


def test_embargo_and_resolution_round() -> None:
    assert S.embargo_seconds() == 1_800 * 12
    assert S.resolution_round(10, 86_400) == 14  # a day is four testnet rounds
    assert S.resolution_round(10, 86_401) == 15


def test_round_model_orders_its_blocks() -> None:
    r = S.round(2, 86_400)
    assert (r.open_block, r.cutoff_block, r.resolve_block) == (2_800, 4_600, 4_600 + 7_200)


@pytest.mark.parametrize(("genesis", "delta"), [(-1, 10), (0, 0)])
def test_rejects_bad_schedules(genesis: int, delta: int) -> None:
    with pytest.raises(ValueError):
        RoundSchedule(genesis, delta)
