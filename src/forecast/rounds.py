"""The round schedule: pure arithmetic on host block numbers (MECHANISM.md section 2.1).

    C_r = G + r * DELTA                 cutoff of round r
    O_r = C_{r-1}                       open: the instance set is fixed here
    window of round r = (C_{r-1}, C_r]  a commitment in it counts for round r

Every miner and validator derives the same rounds from the registry's `G` and `DELTA`
and nothing else, so they agree without talking. Round 0 has no window; round 1 is the
first that accepts forecasts.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

from .protocol import Round


@dataclass(frozen=True)
class RoundSchedule:
    genesis: int
    delta: int
    block_seconds: float = 12.0

    def __post_init__(self) -> None:
        if self.genesis < 0:
            raise ValueError(f"genesis block {self.genesis} is negative")
        if self.delta <= 0:
            raise ValueError(f"round length {self.delta} must be positive")
        if self.block_seconds <= 0:
            raise ValueError("block_seconds must be positive")

    def cutoff(self, r: int) -> int:
        if r < 0:
            raise ValueError(f"round {r} is negative")
        return self.genesis + r * self.delta

    def open(self, r: int) -> int:
        if r < 1:
            raise ValueError(f"round {r} has no window; rounds start at 1")
        return self.cutoff(r - 1)

    def round_for_block(self, block: int) -> int | None:
        """The round whose window (C_{r-1}, C_r] holds `block`; None at or before genesis."""
        if block <= self.genesis:
            return None
        return -(-(block - self.genesis) // self.delta)

    def last_closed(self, block: int) -> int | None:
        """The latest round whose cutoff is at or before `block`, if any round has closed."""
        if block < self.cutoff(1):
            return None
        return (block - self.genesis) // self.delta

    def embargo_seconds(self) -> float:
        """E = DELTA in seconds: how long after the cutoff a sealed forecast stays sealed."""
        return self.delta * self.block_seconds

    def resolution_round(self, r: int, horizon_s: float) -> int:
        """The round in whose window an instance of round `r` with horizon `horizon_s`
        resolves (section 4.5). Arithmetic, so every validator files it identically."""
        return r + math.ceil(horizon_s / (self.delta * self.block_seconds))

    def round(self, r: int, horizon_s: float) -> Round:
        """Round `r` as open, cutoff and the nominal host block its horizon ends at."""
        horizon_blocks = max(1, math.ceil(horizon_s / self.block_seconds))
        return Round(
            id=r,
            open_block=self.open(r),
            cutoff_block=self.cutoff(r),
            resolve_block=self.cutoff(r) + horizon_blocks,
        )
