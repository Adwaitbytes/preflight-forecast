"""Source chains without a network: the backtest's cached mainnet snapshots, or a seeded
synthetic world with the same shape. Both implement `SourceView`.
"""

from __future__ import annotations

import bisect
import hashlib
import math
import random
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .. import ss58
from ..source import NeuronState, SourceView, SubnetNeurons, SubnetState
from .fakes import BlockClock

BURN_MULT = 1.26
BURN_HALF_LIFE = 360


class ClockedSource:
    """A view whose head follows a simulated clock, so a validator in the simulation can
    never resolve an instance from blocks that have not happened yet."""

    def __init__(self, inner: SourceView, now: Callable[[], int]) -> None:
        self.inner = inner
        self._now = now

    def head(self) -> int:
        return min(self.inner.head(), self._now())

    def timestamp(self, block: int) -> float:
        return self.inner.timestamp(block)

    def block_at_or_after(self, timestamp: float) -> int:
        return self.inner.block_at_or_after(timestamp)

    def subnets(self, block: int) -> Mapping[int, SubnetState] | None:
        return self.inner.subnets(block)

    def burn(self, netuid: int, block: int) -> int | None:
        return self.inner.burn(netuid, block)

    def neurons(self, netuid: int, block: int) -> SubnetNeurons | None:
        return self.inner.neurons(netuid, block)


def fake_hotkey(*parts: object) -> str:
    material = "/".join(str(p) for p in parts).encode()
    return ss58.encode(hashlib.blake2b(material, digest_size=32).digest())


# --- backtest snapshots ---------------------------------------------------------------------

_SUBNET_COLUMNS = [
    "netuid", "burn", "tao_in", "tempo", "immunity_period", "num_uids", "max_uids", "moving_price",
]
_NEURON_COLUMNS = [
    "netuid", "uid", "hotkey", "coldkey", "emission", "validator_permit", "block_at_registration",
]


@dataclass
class _Snapshot:
    subnets: dict[int, SubnetState]
    prices: dict[int, float]
    neurons: dict[int, SubnetNeurons] | None = None


class ParquetSource:
    """Mainnet state replayed from `backtest/data/raw/{subnets,neurons}_<block>.parquet`.

    Read only. A block maps to the latest snapshot at or before it, and to nothing when
    that snapshot is more than `max_gap` blocks old, so a hole in the cache voids an
    instance instead of silently reusing stale state.
    """

    def __init__(
        self,
        raw_dir: Path,
        *,
        clock: BlockClock,
        netuids: frozenset[int] | None = None,
        candidates: int = 30,
        max_gap: int = 1_800,
    ) -> None:
        import pyarrow.parquet as pq

        self._pq: Any = pq
        self.raw_dir = raw_dir
        self.clock = clock
        self.max_gap = max_gap
        blocks: set[int] = set()
        for path in raw_dir.glob("subnets_*.parquet"):
            match = re.fullmatch(r"subnets_(\d+)\.parquet", path.name)
            if match and (raw_dir / f"neurons_{match.group(1)}.parquet").exists():
                blocks.add(int(match.group(1)))
        if not blocks:
            raise FileNotFoundError(f"no paired snapshots in {raw_dir}")
        self.blocks = sorted(blocks)
        self._cache: dict[int, _Snapshot] = {}
        if netuids is None:
            last = self._snapshot(self.blocks[-1])
            ranked = sorted(last.subnets.values(), key=lambda s: (-s.tao_in_rao, s.netuid))
            netuids = frozenset(s.netuid for s in ranked[:candidates])
        self.netuids = netuids

    def contiguous_range(self, step: int = 900) -> tuple[int, int]:
        """The longest run of snapshots without a gap wider than `step`."""
        best = (self.blocks[0], self.blocks[0])
        start = self.blocks[0]
        for a, b in zip(self.blocks, self.blocks[1:], strict=False):
            if b - a > step:
                start = b
            if b - start > best[1] - best[0]:
                best = (start, b)
        return best

    def _at(self, block: int) -> int | None:
        i = bisect.bisect_right(self.blocks, block) - 1
        if i < 0 or block - self.blocks[i] > self.max_gap:
            return None
        return self.blocks[i]

    def _snapshot(self, snap: int) -> _Snapshot:
        if snap not in self._cache:
            table = self._pq.read_table(self.raw_dir / f"subnets_{snap}.parquet", columns=_SUBNET_COLUMNS)
            cols = table.to_pydict()
            subnets: dict[int, SubnetState] = {}
            prices: dict[int, float] = {}
            for i, netuid in enumerate(cols["netuid"]):
                subnets[int(netuid)] = SubnetState(
                    netuid=int(netuid),
                    burn_rao=int(cols["burn"][i]),
                    tao_in_rao=int(cols["tao_in"][i]),
                    tempo=int(cols["tempo"][i]),
                    immunity_period=int(cols["immunity_period"][i]),
                    num_uids=int(cols["num_uids"][i]),
                    max_uids=int(cols["max_uids"][i]),
                )
                prices[int(netuid)] = float(cols["moving_price"][i] or 0.0)
            self._cache[snap] = _Snapshot(subnets=subnets, prices=prices)
        return self._cache[snap]

    def _neurons(self, snap: int) -> dict[int, SubnetNeurons]:
        snapshot = self._snapshot(snap)
        if snapshot.neurons is None:
            table = self._pq.read_table(
                self.raw_dir / f"neurons_{snap}.parquet",
                columns=_NEURON_COLUMNS,
                filters=[("netuid", "in", sorted(self.netuids))],
            )
            cols = table.to_pydict()
            grouped: dict[int, list[NeuronState]] = {}
            for i, netuid in enumerate(cols["netuid"]):
                grouped.setdefault(int(netuid), []).append(
                    NeuronState(
                        uid=int(cols["uid"][i]),
                        hotkey=str(cols["hotkey"][i]),
                        coldkey=str(cols["coldkey"][i]),
                        emission_rao=float(cols["emission"][i] or 0.0),
                        validator_permit=bool(cols["validator_permit"][i]),
                        block_at_registration=int(cols["block_at_registration"][i] or 0),
                    )
                )
            out: dict[int, SubnetNeurons] = {}
            for netuid, rows in grouped.items():
                state = snapshot.subnets.get(netuid)
                if state is None:
                    continue
                out[netuid] = SubnetNeurons(
                    netuid=netuid,
                    block=snap,
                    tempo=state.tempo,
                    immunity_period=state.immunity_period,
                    price_tao=snapshot.prices.get(netuid, 0.0),
                    neurons=tuple(sorted(rows, key=lambda n: n.uid)),
                )
            snapshot.neurons = out
        return snapshot.neurons

    def head(self) -> int:
        return self.blocks[-1]

    def timestamp(self, block: int) -> float:
        return self.clock.time_of(block)

    def block_at_or_after(self, timestamp: float) -> int:
        return self.clock.block_at_or_after(timestamp)

    def subnets(self, block: int) -> Mapping[int, SubnetState] | None:
        snap = self._at(block)
        return None if snap is None else self._snapshot(snap).subnets

    def burn(self, netuid: int, block: int) -> int | None:
        state = self.subnets(block)
        if state is None or netuid not in state:
            return None
        return state[netuid].burn_rao

    def neurons(self, netuid: int, block: int) -> SubnetNeurons | None:
        snap = self._at(block)
        if snap is None or netuid not in self.netuids:
            return None
        return self._neurons(snap).get(netuid)


# --- synthetic world ------------------------------------------------------------------------


@dataclass
class _Neuron:
    hotkey: str
    coldkey: str
    level: float  # log emission
    registered: int
    permit: bool


@dataclass
class _Subnet:
    netuid: int
    tao: float
    price: float
    burn: float
    min_burn: float
    pressure: float  # log registration rate, mean-reverting: today's demand predicts tomorrow's
    neurons: list[_Neuron] = field(default_factory=list[_Neuron])


class SyntheticSource:
    """A seeded world with the dynamics the families care about: burns that jump on every
    registration and decay with a 360-block half-life, registration demand that drifts
    slowly (so it is forecastable), pool TAO and prices on random walks, and full subnets
    where each registration prunes the weakest non-immune UID."""

    def __init__(
        self,
        *,
        clock: BlockClock,
        start: int,
        end: int,
        seed: int = 7,
        subnet_count: int = 12,
        uids: int = 48,
        step: int = 300,
        neuron_every: int = 900,
        immunity_period: int = 2_400,
    ) -> None:
        if end <= start:
            raise ValueError("end must be after start")
        self.clock = clock
        self.start = start
        self.end = end
        self.step = step
        self.neuron_every = neuron_every
        self.immunity_period = immunity_period
        rng = random.Random(seed)
        subnets = [
            _Subnet(
                netuid=n,
                tao=math.exp(rng.gauss(math.log(4e4), 0.8)) * 1e9,
                price=math.exp(rng.gauss(math.log(0.02), 0.6)),
                burn=0.0,
                min_burn=math.exp(rng.gauss(math.log(0.05), 0.7)) * 1e9,
                pressure=rng.gauss(-3.0, 0.6),
            )
            for n in range(1, subnet_count + 1)
        ]
        counter = 0
        for s in subnets:
            s.burn = s.min_burn * 2
            for uid in range(uids):
                counter += 1
                s.neurons.append(
                    _Neuron(
                        hotkey=fake_hotkey("syn", seed, counter),
                        coldkey=fake_hotkey("synck", seed, counter),
                        level=rng.gauss(math.log(2e8), 1.0),
                        registered=start - rng.randint(immunity_period, 20 * immunity_period),
                        permit=uid < 4,
                    )
                )
        self._grid: list[int] = []
        self._subnets: list[dict[int, SubnetState]] = []
        self._neuron_grid: list[int] = []
        self._neurons: list[dict[int, SubnetNeurons]] = []
        decay = 0.5 ** (step / BURN_HALF_LIFE)
        for block in range(start, end + 1, step):
            for s in subnets:
                s.pressure = -3.0 + 0.995 * (s.pressure + 3.0) + rng.gauss(0, 0.08)
                s.tao *= math.exp(rng.gauss(0, 0.004))
                s.price *= math.exp(rng.gauss(0, 0.006))
                s.burn = max(s.min_burn, s.burn * decay)
                for _ in range(_poisson(rng, math.exp(s.pressure) * step / 100)):
                    s.burn *= BURN_MULT
                    counter += 1
                    self._replace_weakest(s, block, rng, counter, seed)
                for n in s.neurons:
                    n.level += rng.gauss(0, 0.02)
            self._grid.append(block)
            self._subnets.append(
                {
                    s.netuid: SubnetState(
                        netuid=s.netuid,
                        burn_rao=round(s.burn),
                        tao_in_rao=round(s.tao),
                        tempo=360,
                        immunity_period=immunity_period,
                        num_uids=uids,
                        max_uids=uids,
                    )
                    for s in subnets
                }
            )
            if (block - start) % neuron_every == 0:
                self._neuron_grid.append(block)
                self._neurons.append({s.netuid: self._freeze(s, block) for s in subnets})

    def _replace_weakest(self, s: _Subnet, block: int, rng: random.Random, counter: int, seed: int) -> None:
        candidates = [
            (n.level, uid)
            for uid, n in enumerate(s.neurons)
            if not n.permit and block - n.registered >= self.immunity_period
        ]
        if not candidates:
            return
        _, uid = min(candidates)
        s.neurons[uid] = _Neuron(
            hotkey=fake_hotkey("syn", seed, counter),
            coldkey=fake_hotkey("synck", seed, counter),
            level=rng.gauss(math.log(5e7), 1.0),
            registered=block,
            permit=False,
        )

    def _freeze(self, s: _Subnet, block: int) -> SubnetNeurons:
        return SubnetNeurons(
            netuid=s.netuid,
            block=block,
            tempo=360,
            immunity_period=self.immunity_period,
            price_tao=s.price,
            neurons=tuple(
                NeuronState(
                    uid=uid,
                    hotkey=n.hotkey,
                    coldkey=n.coldkey,
                    emission_rao=0.0 if n.permit else math.exp(n.level),
                    validator_permit=n.permit,
                    block_at_registration=n.registered,
                )
                for uid, n in enumerate(s.neurons)
            ),
        )

    @staticmethod
    def _index(grid: list[int], block: int) -> int | None:
        i = bisect.bisect_right(grid, block) - 1
        return None if i < 0 else i

    def head(self) -> int:
        return self.end

    def timestamp(self, block: int) -> float:
        return self.clock.time_of(block)

    def block_at_or_after(self, timestamp: float) -> int:
        return self.clock.block_at_or_after(timestamp)

    def subnets(self, block: int) -> Mapping[int, SubnetState] | None:
        i = self._index(self._grid, block)
        return None if i is None or block > self.end else self._subnets[i]

    def burn(self, netuid: int, block: int) -> int | None:
        state = self.subnets(block)
        if state is None or netuid not in state:
            return None
        return state[netuid].burn_rao

    def neurons(self, netuid: int, block: int) -> SubnetNeurons | None:
        i = self._index(self._neuron_grid, block)
        if i is None or block > self.end:
            return None
        return self._neurons[i].get(netuid)


def _poisson(rng: random.Random, mean: float) -> int:
    # Knuth's method; the means here are small.
    limit = math.exp(-mean)
    k, p = 0, 1.0
    while True:
        p *= rng.random()
        if p <= limit:
            return k
        k += 1
