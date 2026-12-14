"""A source chain replayed onto a host chain's clock: the localnet stand-in for mainnet.

On a localnet there is no mainnet to forecast, and short horizons on the live finney
entrypoint would need history the public archive no longer serves us. Instead the
backtest's cached mainnet panels are replayed, one mainnet block per host block:

    source block  origin + h   is shown while the host is at block h

Block numbers stay mainnet numbers, so every family, the prune model and their
`BLOCKS_PER_DAY` arithmetic read exactly what they read in production, and a round of
`DELTA` host blocks spans `DELTA` mainnet blocks. Time comes from the host: a source
block's timestamp is its host block's, so the validator's host-to-source mapping is
exact. Mainnet therefore runs as fast as the host makes blocks (about 36 times real time
on the devnet image's 0.33 s blocks).

Nothing beyond the host's best head can be read, so no miner can look at a future the
validator has not reached yet; the panel file itself is public, which the run documents.
"""

from __future__ import annotations

import math
import time
from collections.abc import Callable, Mapping

from .host import HostChain
from .source import SourceView, SubnetNeurons, SubnetState, search_block

HEAD_TTL_S = 0.5


class ReplaySource:
    def __init__(
        self,
        panel: SourceView,
        host: HostChain,
        *,
        origin: int,
        block_seconds: float,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if origin < 0:
            raise ValueError(f"origin {origin} is negative")
        if block_seconds <= 0:
            raise ValueError("block_seconds must be positive")
        self.panel = panel
        self.host = host
        self.origin = origin
        self.block_seconds = block_seconds
        self._clock = clock
        self._best: tuple[float, int] | None = None
        self._times: dict[int, float] = {}

    def _best_head(self) -> int:
        """The host's best block, re-read at most every HEAD_TTL_S: families read the
        source thousands of times per round."""
        now = self._clock()
        if self._best is None or now - self._best[0] > HEAD_TTL_S:
            self._best = (now, self.host.head())
        return self._best[1]

    def _host_time(self, host_block: int) -> float:
        if host_block not in self._times:
            self._times[host_block] = self.host.timestamp(host_block)
        return self._times[host_block]

    def head(self) -> int:
        return min(self.panel.head(), self.origin + self.host.finalized())

    def timestamp(self, block: int) -> float:
        """The host timestamp of the host block replaying `block`. Block 0 of the host has
        no timestamp and later blocks may not exist yet, so both ends extrapolate."""
        h = block - self.origin
        best = self._best_head()
        if h > best:
            return self._host_time(best) + (h - best) * self.block_seconds
        if h < 1:
            return self._host_time(1) + (h - 1) * self.block_seconds
        return self._host_time(h)

    def block_at_or_after(self, timestamp: float) -> int:
        best = self._best_head()
        last = self._host_time(best)
        if timestamp > last:
            return self.origin + best + math.ceil((timestamp - last) / self.block_seconds)
        first = self._host_time(1)
        if timestamp <= first:
            return self.origin + 1 - math.floor((first - timestamp) / self.block_seconds)
        return self.origin + search_block(self._host_time, timestamp, 1, best)

    def _visible(self, block: int) -> bool:
        return block - self.origin <= self._best_head()

    def subnets(self, block: int) -> Mapping[int, SubnetState] | None:
        return self.panel.subnets(block) if self._visible(block) else None

    def burn(self, netuid: int, block: int) -> int | None:
        return self.panel.burn(netuid, block) if self._visible(block) else None

    def neurons(self, netuid: int, block: int) -> SubnetNeurons | None:
        return self.panel.neurons(netuid, block) if self._visible(block) else None
