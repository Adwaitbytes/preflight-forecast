"""A small simulated network for integration tests: fake host and beacon, synthetic source."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from forecast.registry import LoadedRegistry, load_registry, parse_registry
from forecast.sim.fakes import BlockClock, FakeBeacon, FakeHost
from forecast.sim.worlds import ClockedSource, SyntheticSource, fake_hotkey

ROOT = Path(__file__).resolve().parent.parent
NETUID = 42
CLOCK = BlockClock(genesis_time=1_700_000_000.0)
START = 1_000_000
GENESIS = START + 3 * 7_200


def small_registry(**overrides: object) -> LoadedRegistry:
    data = load_registry(ROOT / "registry" / "testnet.json").registry.model_dump(mode="json")
    data.update(genesis_block=GENESIS, history_days=2.0, n_min=2)
    for spec in data["families"]:
        spec["subnets"] = 3
        if spec["family"] == "prune":
            spec["per_subnet"] = 2
            spec["horizon_s"] = 86_400
        if spec["family"] == "pay_per_seat":
            spec["horizon_s"] = 86_400
    data.update(overrides)
    return parse_registry(json.dumps(data).encode())


@dataclass
class Net:
    host: FakeHost
    beacon: FakeBeacon
    source: ClockedSource
    world: SyntheticSource
    loaded: LoadedRegistry
    owner: str
    validator: str


def network(days: float = 9.0, **overrides: object) -> Net:
    loaded = small_registry(**overrides)
    world = SyntheticSource(clock=CLOCK, start=START, end=START + round(days * 7_200), subnet_count=6, uids=16)
    host = FakeHost(netuid=NETUID, clock=CLOCK, head_block=GENESIS)
    beacon = FakeBeacon(now=lambda: host.timestamp(host.head_block))
    source = ClockedSource(world, now=lambda: host.head_block)
    owner, validator = fake_hotkey("t-owner"), fake_hotkey("t-val")
    host.register(owner, 0, fake_hotkey("t-owner-ck"))
    host.register(validator, 1, fake_hotkey("t-val-ck"))
    host.owner = owner
    return Net(host, beacon, source, world, loaded, owner, validator)
