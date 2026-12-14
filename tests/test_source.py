from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from forecast.source import ChainSource, block_at_or_before, search_block, universe

from .fakes import FnSource, subnet


def world() -> FnSource:
    state = {
        0: subnet(0, tao=10**15),  # root never appears
        1: subnet(1, tao=500),
        2: subnet(2, tao=900),
        3: subnet(3, tao=900, full=False),
        4: subnet(4, tao=100),
    }
    return FnSource(subnets_fn=lambda block: state)


def test_universe_ranks_by_pool_tao_then_netuid() -> None:
    assert universe(world(), 10, 3, frozenset()) == [2, 3, 1]


def test_universe_excludes_root_and_the_host() -> None:
    assert universe(world(), 10, 10, frozenset({2})) == [3, 1, 4]


def test_universe_filters() -> None:
    assert universe(world(), 10, 10, frozenset(), where=lambda s: s.full) == [2, 1, 4]


def test_universe_without_state_is_empty() -> None:
    assert universe(FnSource(), 10, 5, frozenset()) == []


def test_search_block_finds_the_first_block_at_or_after() -> None:
    times = {b: 100.0 + 12 * b for b in range(0, 1000)}
    assert search_block(times.__getitem__, 100.0 + 12 * 500, 0, 999) == 500
    assert search_block(times.__getitem__, 100.0 + 12 * 500 + 1, 0, 999) == 501
    assert search_block(times.__getitem__, 0.0, 0, 999) == 0
    assert search_block(times.__getitem__, 1e12, 0, 999) == 999


def test_block_at_or_before_maps_a_block_to_itself_on_one_chain() -> None:
    view = FnSource()
    assert block_at_or_before(view, view.timestamp(1234)) == 1234
    assert block_at_or_before(view, view.timestamp(1234) + 11.0) == 1234


@dataclass
class FakeSubnets:
    graph: Any

    def metagraph(self, netuid: int, block: int | None = None, *, commitments: bool = True) -> Any:
        assert commitments is False
        return self.graph


@dataclass
class FakeClient:
    maps: dict[str, list[tuple[Any, Any]]]
    graph: Any = None
    finalized_block: int = 5_000
    calls: list[tuple[str, int | None]] = field(default_factory=list[tuple[str, int | None]])
    failures: list[Exception] = field(default_factory=list[Exception])  # raised first, in order
    always_fail: Exception | None = None

    def __post_init__(self) -> None:
        self.subnets = FakeSubnets(self.graph)

    def query_map(self, item: Any, params: list[Any] | None = None, *, block: int | None = None) -> list[tuple[Any, Any]]:
        if self.always_fail is not None:
            raise self.always_fail
        if self.failures:
            raise self.failures.pop(0)
        self.calls.append((item.name, block))
        return self.maps[item.name]

    def query(self, item: Any, params: list[Any] | None = None, *, block: int | None = None) -> Any:
        return 77

    def timestamp(self, block: int | None = None) -> datetime:
        assert block is not None
        return datetime.fromtimestamp(1_700_000_000 + 12 * block, tz=UTC)


def test_chain_source_reads_maps_once_per_block() -> None:
    client = FakeClient(
        maps={
            "SubnetTAO": [(1, 10), (2, 20)],
            "Burn": [(1, SimpleNamespace(rao=5)), (2, 6)],
            "Tempo": [(1, 99), (2, 360)],
            "ImmunityPeriod": [(1, 100), (2, 200)],
            "SubnetworkN": [(1, 256), (2, 10)],
            "MaxAllowedUids": [(1, 256), (2, 256)],
        }
    )
    view = ChainSource(client)
    state = view.subnets(100)
    assert state is not None and state[1].burn_rao == 5 and state[1].full and not state[2].full
    assert view.burn(2, 100) == 6 and view.burn(3, 100) is None
    view.subnets(100)
    assert sum(1 for name, _ in client.calls if name == "Burn") == 1


def test_chain_source_neurons_from_the_metagraph() -> None:
    neuron = SimpleNamespace(
        uid=3, hotkey="hk", coldkey="ck", emission=SimpleNamespace(rao=1234), validator_permit=False,
        block_at_registration=9, incentive=0.25, last_update=80,
    )
    graph = SimpleNamespace(neurons=[neuron], moving_price=0.5, price=0.4, tempo=360, owner_hotkey="hk")
    view = ChainSource(FakeClient(maps={}, graph=graph))
    state = view.neurons(7, 100)
    assert state is not None
    assert state.price_tao == 0.5 and state.immunity_period == 77
    holder = state.holder(3)
    assert holder is not None and holder.emission_rao == 1234.0
    assert (holder.incentive, holder.last_update, holder.is_owner) == (0.25, 80, True)


def test_chain_source_finds_blocks_by_time() -> None:
    view = ChainSource(FakeClient(maps={}))
    assert view.block_at_or_after(1_700_000_000 + 12 * 4_000) == 4_000
    assert view.block_at_or_after(1_700_000_000 + 12 * 4_000 + 1) == 4_001
    assert view.block_at_or_after(1_700_000_000 + 12 * 6_000) == 6_000  # past the head: extrapolated


def test_chain_source_waits_out_a_policy_refusal() -> None:
    from bittensor.result import RpcPolicyError

    client = FakeClient(maps={"Burn": [(1, 5)]}, failures=[RpcPolicyError("budget exhausted")])
    slept: list[float] = []
    view = ChainSource(client, backoff_s=10.0, sleep=slept.append)
    assert view.burn(1, 100) == 5
    assert slept == [10.0]


def test_chain_source_gives_up_after_its_retries() -> None:
    from bittensor.result import RpcPolicyError

    client = FakeClient(maps={}, always_fail=RpcPolicyError("no"))
    view = ChainSource(client, retries=2, sleep=lambda s: None)
    with pytest.raises(RpcPolicyError):
        view.burn(1, 100)


def test_chain_source_disk_cache_survives_a_restart(tmp_path: Path) -> None:
    client = FakeClient(maps={"Burn": [(1, 5)]})
    ChainSource(client, cache_path=tmp_path / "c.sqlite").burn(1, 100)
    calls = len(client.calls)
    again = ChainSource(client, cache_path=tmp_path / "c.sqlite")
    assert again.burn(1, 100) == 5
    assert len(client.calls) == calls  # served from disk
    again.burn(1, 6_000)  # past the finalized head: read, but never written to disk
    third = ChainSource(client, cache_path=tmp_path / "c.sqlite")
    third.burn(1, 6_000)
    assert [c for c in client.calls if c[1] == 6_000] == [("Burn", 6_000), ("Burn", 6_000)]
