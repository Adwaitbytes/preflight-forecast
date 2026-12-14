"""The simulation harness itself: fakes keep the pallet's and drand's contracts, the worlds
are deterministic, and a short end-to-end run shows every defence firing."""

from __future__ import annotations

from collections import Counter
from pathlib import Path

import pytest

from forecast.admission import Opening, Rejection
from forecast.engine import MinerScore
from forecast.sealing import SealingError, TimelockFailed, TimelockNotReady, commitment_info
from forecast.sim.fakes import BlockClock, FakeBeacon, FakeHost
from forecast.sim.run import run
from forecast.sim.worlds import ParquetSource, SyntheticSource, fake_hotkey

ROOT = Path(__file__).resolve().parent.parent
CLOCK = BlockClock(genesis_time=1_700_000_000.0)


def test_block_clock_round_trips() -> None:
    assert CLOCK.block_at_or_after(CLOCK.time_of(1234)) == 1234
    assert CLOCK.block_at_or_after(CLOCK.time_of(1234) + 0.5) == 1235


def test_fake_beacon_keeps_drands_contract() -> None:
    now = [1_750_000_000.0]
    beacon = FakeBeacon(now=lambda: now[0])
    target = beacon.current_round() + 5
    a = beacon.seal(b"same", target)
    b = beacon.seal(b"same", target)
    assert a != b and len(a) == 4 + 244  # randomised, real-sized
    with pytest.raises(TimelockNotReady):
        beacon.open(a, target)
    now[0] += 30
    assert beacon.open(a, target) == b"same"
    with pytest.raises(TimelockFailed):
        beacon.open(a, target - 1)
    with pytest.raises(TimelockFailed):
        beacon.open(b"forged", target)
    with pytest.raises(SealingError):
        beacon.seal(b"late", beacon.current_round())


def test_fake_host_keeps_the_pallets_contract() -> None:
    host = FakeHost(netuid=1, clock=CLOCK, head_block=100)
    host.register("hk", 3, "ck", block=0)
    info = commitment_info(b"\x01" * 600, 5)
    assert host.submit_commitment(1, info, "stranger").message == "AccountNotAllowedCommit"
    assert host.submit_commitment(1, info, "hk").success
    assert host.commitments(1, 100) == []  # lands in the next block
    assert [c.block for c in host.commitments(1, 101)] == [101]
    host.head_block = 101
    assert host.used_space(1, "hk") == 608
    for _ in range(4):
        host.submit_commitment(1, info, "hk")
    assert host.submit_commitment(1, info, "hk").message == "SpaceLimitExceeded"
    host.register("hk2", 3, "ck2", block=200)  # replaces uid 3
    assert host.uids(1, 150) == {"hk": 3}
    assert host.uids(1, 250) == {"hk2": 3}
    assert host.coldkeys(["hk", "hk2"], 250) == {"hk2": "ck2"}


def test_synthetic_world_is_deterministic_and_prunes() -> None:
    a = SyntheticSource(clock=CLOCK, start=0, end=30_000, subnet_count=3, uids=12)
    b = SyntheticSource(clock=CLOCK, start=0, end=30_000, subnet_count=3, uids=12)
    assert a.subnets(20_000) == b.subnets(20_000)
    assert a.neurons(1, 27_000) == b.neurons(1, 27_000)
    before, after = a.neurons(1, 0), a.neurons(1, 30_000)
    assert before is not None and after is not None
    assert {n.hotkey for n in before.neurons} != {n.hotkey for n in after.neurons}
    assert a.burn(1, 40_000) is None and a.subnets(-1) is None


def test_parquet_source_reads_snapshots(tmp_path: Path) -> None:
    import pyarrow as pa
    import pyarrow.parquet as pq

    for block in (900, 1_800, 4_500):
        pq.write_table(
            pa.table({
                "block": [block] * 2, "netuid": [0, 5], "burn": [1, block], "tao_in": [9, 8],
                "tempo": [100, 360], "immunity_period": [10, 20], "num_uids": [4, 4], "max_uids": [4, 4],
                "moving_price": [0.0, 0.5],
            }),
            tmp_path / f"subnets_{block}.parquet",
        )
        pq.write_table(
            pa.table({
                "block": [block], "netuid": [5], "uid": [0], "hotkey": [fake_hotkey(block)], "coldkey": ["ck"],
                "incentive": [0.0], "emission": [1e9], "dividends": [0.0], "block_at_registration": [10.0],
                "validator_permit": [False], "total_stake": [0.0], "last_update": [0.0],
            }),
            tmp_path / f"neurons_{block}.parquet",
        )
    view = ParquetSource(tmp_path, clock=CLOCK)
    assert view.contiguous_range() == (900, 1_800)
    assert view.burn(5, 2_000) == 1_800  # latest snapshot at or before
    assert view.burn(5, 3_700) is None  # older than max_gap
    state = view.neurons(5, 4_600)
    assert state is not None and state.price_tao == 0.5 and state.neurons[0].emission_rao == 1e9
    assert view.head() == 4_500


def test_end_to_end_simulation_shows_the_defences() -> None:
    result = run(registry_path=ROOT / "registry" / "testnet.json", data_dir=None, synthetic=True, synthetic_days=11.0)
    by_name = {a.name: a for a in result.actors}
    rows = {m.uid: m for m in result.table.miners}

    def row(name: str) -> MinerScore:
        return rows[by_name[name].uid]

    outcomes: dict[str, Counter[str]] = {a.name: result.outcomes.get(a.hotkey, Counter()) for a in result.actors}
    assert set(outcomes["replayer"]) == {Rejection.S6_DUPLICATE.value}
    assert set(outcomes["late"]) == {Rejection.S4_EARLY_REVEAL.value}
    assert outcomes["informed"][Opening.OK.value] == result.rounds[1]
    assert row("informed").eligible and row("informed").weight > 0.9
    for name in ("persistence", "lazy", "lag-copier", "replayer", "late", "sybil-1", "sybil-2", "sybil-3"):
        assert row(name).weight == 0.0, name
    assert len({row(f"sybil-{i}").component for i in (1, 2, 3)}) == 1  # one coldkey, one component
    assert result.registry_check is None
    assert result.replay_sha256 == result.table.sha256
