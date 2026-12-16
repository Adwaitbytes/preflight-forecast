"""The source chain as the target families see it: subnet and neuron state at a block.

Families never talk to bittensor directly. They read a `SourceView`, so the same
resolver, baseline and strategy code runs against the live archive (`ChainSource`), the
backtest's cached snapshots, or a synthetic world in tests and the simulator. Every read
names its block, so the answer never depends on when it is asked. A read that has no data
returns None; the caller voids or abstains rather than guess.
"""

from __future__ import annotations

import logging
import pickle
import sqlite3
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

log = logging.getLogger("forecast.source")

RAO_PER_TAO = 1_000_000_000
BLOCKS_PER_DAY = 7_200
ROOT_NETUID = 0


@dataclass(frozen=True)
class SubnetState:
    netuid: int
    burn_rao: int
    tao_in_rao: int  # TAO reserve in the subnet pool: the ranking key for target universes
    tempo: int
    immunity_period: int
    num_uids: int
    max_uids: int

    @property
    def full(self) -> bool:
        """Only a full subnet prunes: a new registration replaces the weakest UID."""
        return self.num_uids >= self.max_uids


@dataclass(frozen=True, slots=True)
class NeuronState:
    uid: int
    hotkey: str
    coldkey: str
    emission_rao: float  # alpha emitted to the UID at its last epoch, in rao
    validator_permit: bool
    block_at_registration: int
    incentive: float = 0.0  # share of the miner pool, for models
    last_update: int = 0  # block of the UID's last weight set or serve, for staleness
    is_owner: bool = False  # the subnet owner's UID, which the chain never prunes


@dataclass(frozen=True)
class SubnetNeurons:
    netuid: int
    block: int
    tempo: int
    immunity_period: int
    price_tao: float  # moving TAO price of one alpha
    neurons: tuple[NeuronState, ...]

    def holder(self, uid: int) -> NeuronState | None:
        for neuron in self.neurons:
            if neuron.uid == uid:
                return neuron
        return None


class SourceView(Protocol):
    def head(self) -> int:
        """The latest block safe to read (finalized)."""
        ...

    def timestamp(self, block: int) -> float:
        """Unix seconds of a block."""
        ...

    def block_at_or_after(self, timestamp: float) -> int:
        """The first block whose timestamp is at least `timestamp` (section 2.1)."""
        ...

    def subnets(self, block: int) -> Mapping[int, SubnetState] | None: ...

    def burn(self, netuid: int, block: int) -> int | None: ...

    def neurons(self, netuid: int, block: int) -> SubnetNeurons | None: ...


def universe(
    view: SourceView,
    block: int,
    size: int,
    exclude: frozenset[int],
    where: Callable[[SubnetState], bool] | None = None,
) -> list[int]:
    """The `size` subnets with the most TAO in their pool at `block`, ties by netuid.

    Pool TAO is where the money is, so these are the targets users ask about, and their
    burns are the most expensive to push around (section 5.9). Root and the excluded
    netuids (always the host subnet) never appear."""
    state = view.subnets(block)
    if state is None:
        return []
    ranked = sorted(
        (
            s
            for s in state.values()
            if s.netuid != ROOT_NETUID and s.netuid not in exclude and (where is None or where(s))
        ),
        key=lambda s: (-s.tao_in_rao, s.netuid),
    )
    return [s.netuid for s in ranked[:size]]


# The SDK's transport errors, by name: importing bittensor takes seconds, and its
# RpcConnectionError does not derive from the builtin ConnectionError.
_SDK_CONNECTION_ERRORS = frozenset({"RpcConnectionError", "RpcPolicyError", "ConnectionNotReady"})


def connection_lost(error: BaseException) -> bool:
    """Whether `error` says the endpoint was unreachable, rather than that it has no data:
    the read is worth repeating later, and its absence must not be recorded as an answer."""
    if isinstance(error, ConnectionError | TimeoutError | OSError):
        return True
    return any(cls.__name__ in _SDK_CONNECTION_ERRORS for cls in type(error).__mro__)


def block_at_or_before(view: SourceView, timestamp: float) -> int:
    """The last block whose timestamp is at most `timestamp`: the information cutoff of a
    host moment on the source chain. On a single chain it maps a block to itself."""
    return max(0, view.block_at_or_after(timestamp + 1e-3) - 1)


def search_block(timestamp_of: Callable[[int], float], target: float, low: int, high: int) -> int:
    """Binary search for the first block in [low, high] with timestamp >= target; `high`
    when none is. `timestamp_of` maps a block to unix seconds and must be non-decreasing."""
    if low > high:
        raise ValueError(f"empty search range [{low}, {high}]")
    while low < high:
        mid = (low + high) // 2
        if timestamp_of(mid) >= target:
            high = mid
        else:
            low = mid + 1
    return low


class ChainSource:
    """A live `SourceView` over a bittensor archive node. Read only.

    Built on the SDK's blocking client: `subnets.metagraph` for neurons, storage maps for
    the universe, `timestamp` for block times. History at a fixed finalized block never
    changes, so every read is cached in memory and, given `cache_path`, on disk: the public
    archive meters historical reads per source, and a restart should not spend that budget
    twice. When the endpoint refuses a read under its traffic policy, the read waits and
    retries instead of failing the round.
    """

    def __init__(
        self,
        client: Any,
        *,
        cache_path: Path | None = None,
        retries: int = 4,
        backoff_s: float = 65.0,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._client = client
        self._cache: dict[tuple[str, int, int], Any] = {}
        self._retries = retries
        self._backoff_s = backoff_s
        self._sleep = sleep
        self._disk: sqlite3.Connection | None = None
        if cache_path is not None:
            self._disk = sqlite3.connect(str(cache_path))
            self._disk.execute("CREATE TABLE IF NOT EXISTS reads (key TEXT PRIMARY KEY, value BLOB NOT NULL)")
        self._finalized: int | None = None

    def _read(self, read: Callable[[], Any]) -> Any:
        from bittensor.result import RpcPolicyError

        for attempt in range(self._retries + 1):
            try:
                return read()
            except RpcPolicyError as error:
                if attempt == self._retries:
                    raise
                wait = self._backoff_s * (attempt + 1)
                log.warning("archive refused a read (%s); retrying in %.0f s", error, wait)
                self._sleep(wait)
        raise AssertionError("unreachable")

    def _cached(self, kind: str, netuid: int, block: int, read: Callable[[], Any]) -> Any:
        key = (kind, netuid, block)
        if key in self._cache:
            return self._cache[key]
        disk_key = f"{kind}:{netuid}:{block}"
        if self._disk is not None:
            row = self._disk.execute("SELECT value FROM reads WHERE key = ?", (disk_key,)).fetchone()
            if row is not None:
                # Our own cache file, written below from our own reads.
                self._cache[key] = pickle.loads(row[0])
                return self._cache[key]
        value = self._read(read)
        self._cache[key] = value
        if self._disk is not None and block <= self._final_head():
            with self._disk:
                self._disk.execute(
                    "INSERT OR REPLACE INTO reads VALUES (?, ?)", (disk_key, pickle.dumps(value))
                )
        return value

    def _final_head(self) -> int:
        if self._finalized is None:
            self._finalized = self.head()
        return self._finalized

    def head(self) -> int:
        head = int(self._read(lambda: self._client.finalized_block))
        self._finalized = head
        return head

    def timestamp(self, block: int) -> float:
        return float(
            self._cached("ts", -1, block, lambda: self._client.timestamp(block).timestamp())
        )

    def subnets(self, block: int) -> Mapping[int, SubnetState] | None:
        return self._cached("subnets", -1, block, lambda: self._subnets(block))

    def burn(self, netuid: int, block: int) -> int | None:
        # One map read serves every subnet's burn at this block.
        burns: dict[int, int] = self._cached("burns", -1, block, lambda: self._burns(block))
        return burns.get(netuid)

    def neurons(self, netuid: int, block: int) -> SubnetNeurons | None:
        return self._cached("neurons", netuid, block, lambda: self._neurons(netuid, block))

    def block_at_or_after(self, timestamp: float) -> int:
        head = self.head()
        if self.timestamp(head) < timestamp:
            # Not produced yet: extrapolate at 12 s so callers can wait for it.
            return head + max(1, round((timestamp - self.timestamp(head)) / 12.0))
        low = max(0, head - round((self.timestamp(head) - timestamp) / 12.0) - 600)
        while low > 0 and self.timestamp(low) >= timestamp:
            low = max(0, low - 7_200)
        return search_block(self.timestamp, timestamp, low, head)

    def _subnets(self, block: int) -> Mapping[int, SubnetState] | None:
        import bittensor as bt

        st = bt.storage.SubtensorModule
        tao = dict(self._client.query_map(st.SubnetTAO, block=block))
        burns: dict[int, int] = self._cached("burns", -1, block, lambda: self._burns(block))
        tempos = dict(self._client.query_map(st.Tempo, block=block))
        immunity = dict(self._client.query_map(st.ImmunityPeriod, block=block))
        counts = dict(self._client.query_map(st.SubnetworkN, block=block))
        limits = dict(self._client.query_map(st.MaxAllowedUids, block=block))
        out: dict[int, SubnetState] = {}
        for key, reserve in tao.items():
            netuid = int(key)
            out[netuid] = SubnetState(
                netuid=netuid,
                burn_rao=burns.get(netuid, 0),
                tao_in_rao=_rao(reserve),
                tempo=int(tempos.get(key, 360)),
                immunity_period=int(immunity.get(key, 0)),
                num_uids=int(counts.get(key, 0)),
                max_uids=int(limits.get(key, 0)),
            )
        return out

    def _burns(self, block: int) -> dict[int, int]:
        import bittensor as bt

        rows = self._client.query_map(bt.storage.SubtensorModule.Burn, block=block)
        return {int(netuid): _rao(value) for netuid, value in rows}

    def _neurons(self, netuid: int, block: int) -> SubnetNeurons | None:
        graph = self._client.subnets.metagraph(netuid, block=block, commitments=False)
        if graph is None:
            return None
        immunity = self._client.query(
            ("SubtensorModule", "ImmunityPeriod"), [netuid], block=block
        )
        neurons = tuple(
            NeuronState(
                uid=int(n.uid),
                hotkey=str(n.hotkey),
                coldkey=str(n.coldkey),
                emission_rao=float(_rao(n.emission)),
                validator_permit=bool(n.validator_permit),
                block_at_registration=int(n.block_at_registration),
                incentive=float(n.incentive),
                last_update=int(n.last_update),
                is_owner=str(n.hotkey) == str(graph.owner_hotkey),
            )
            for n in graph.neurons
        )
        price = graph.moving_price if graph.moving_price is not None else graph.price
        return SubnetNeurons(
            netuid=netuid,
            block=block,
            tempo=int(graph.tempo),
            immunity_period=int(immunity or 0),
            price_tao=float(price or 0.0),
            neurons=neurons,
        )


def _rao(value: Any) -> int:
    rao = getattr(value, "rao", None)
    if rao is not None:
        return int(rao)
    return int(value)
