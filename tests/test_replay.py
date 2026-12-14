"""The localnet replay: mainnet block numbers on the host's clock, and nothing past its head."""

from __future__ import annotations

import pytest

from forecast.replay import ReplaySource
from forecast.sim.fakes import BlockClock, FakeHost
from forecast.source import block_at_or_before

from .fakes import FnSource, subnet

ORIGIN = 9_500_000
CLOCK = BlockClock(genesis_time=1_765_000_000.0, block_seconds=0.25)


def replay(head: int = 1_000, panel_head: int = 10**9) -> tuple[ReplaySource, FakeHost, FnSource]:
    host = FakeHost(netuid=7, clock=CLOCK, head_block=head)
    panel = FnSource(
        subnets_fn=lambda block: {1: subnet(1, tao=block)},
        burn_fn=lambda netuid, block: block,
        head_block=panel_head,
    )
    return ReplaySource(panel, host, origin=ORIGIN, block_seconds=0.25), host, panel


def test_a_mainnet_block_takes_its_host_blocks_time() -> None:
    view, host, _ = replay()
    assert view.timestamp(ORIGIN + 400) == host.timestamp(400)
    assert view.block_at_or_after(host.timestamp(400)) == ORIGIN + 400
    assert view.block_at_or_after(host.timestamp(400) + 0.01) == ORIGIN + 401
    assert block_at_or_before(view, host.timestamp(400)) == ORIGIN + 400


def test_times_extrapolate_past_the_head_and_before_block_one() -> None:
    view, host, _ = replay(head=1_000)
    assert view.timestamp(ORIGIN + 1_040) == pytest.approx(host.timestamp(1_000) + 40 * 0.25)
    assert view.block_at_or_after(host.timestamp(1_000) + 10.0) == ORIGIN + 1_040
    assert view.timestamp(ORIGIN - 9) == pytest.approx(host.timestamp(1) - 10 * 0.25)
    assert view.block_at_or_after(host.timestamp(1) - 2.5) == ORIGIN - 9


def test_nothing_past_the_hosts_head_can_be_read() -> None:
    view, _, _ = replay(head=1_000)
    assert view.burn(1, ORIGIN + 1_000) == ORIGIN + 1_000
    assert view.subnets(ORIGIN + 1_000) is not None
    assert view.burn(1, ORIGIN + 1_001) is None
    assert view.subnets(ORIGIN + 1_001) is None
    assert view.neurons(1, ORIGIN + 1_001) is None


def test_the_head_is_re_read_once_its_short_cache_expires() -> None:
    now = [0.0]
    host = FakeHost(netuid=7, clock=CLOCK, head_block=1_000)
    view = ReplaySource(
        FnSource(burn_fn=lambda netuid, block: block), host, origin=ORIGIN, block_seconds=0.25, clock=lambda: now[0]
    )
    assert view.burn(1, ORIGIN + 1_001) is None
    host.head_block = 1_001
    assert view.burn(1, ORIGIN + 1_001) is None  # still cached
    now[0] += 1.0
    assert view.burn(1, ORIGIN + 1_001) == ORIGIN + 1_001


def test_head_follows_the_hosts_finalized_block_and_stops_at_the_panels_end() -> None:
    view, _, _ = replay(head=1_000)
    assert view.head() == ORIGIN + 1_000
    capped, _, _ = replay(head=1_000, panel_head=ORIGIN + 10)
    assert capped.head() == ORIGIN + 10


def test_bad_arguments_are_refused() -> None:
    _, host, panel = replay()
    with pytest.raises(ValueError):
        ReplaySource(panel, host, origin=-1, block_seconds=0.25)
    with pytest.raises(ValueError):
        ReplaySource(panel, host, origin=ORIGIN, block_seconds=0.0)
