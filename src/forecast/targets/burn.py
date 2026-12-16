"""burn_avg: the registration burn of a subnet, averaged over the day before T.

    y(T) = mean of Burn[netuid] at the 24 blocks b, b - 300, ..., b - 6,900, where b is
           the last multiple of 300 at or before T                     (in TAO)

The samples sit on a fixed 300-block grid, so consecutive rounds and the baseline's
history share almost every read.

A day average rather than a point value (section 5.9, defence 2): the burn jumps 26% per
registration and halves every 360 blocks, so lifting the average means registering again
and again through the whole day, not once just before T.
"""

from __future__ import annotations

from ..codec import Quantiles, Slot
from ..source import SourceView, universe
from .base import ContinuousFamily, Instance, burn_tao

SAMPLES = 24
SAMPLE_EVERY = 300


class BurnAverage(ContinuousFamily):
    def instances(self, view: SourceView, open_block: int) -> list[Instance]:
        return [
            Instance(family_id=self.id, key=f"sn{netuid}", netuid=netuid)
            for netuid in universe(view, open_block, self.spec.subnets, self.exclude)
        ]

    def _quantity(self, view: SourceView, instance: Instance, block: int) -> float | None:
        last = block - block % SAMPLE_EVERY
        if last - SAMPLE_EVERY * (SAMPLES - 1) < 0:
            return None
        samples: list[float] = []
        for j in range(SAMPLES):
            burn = burn_tao(view, instance.netuid, last - SAMPLE_EVERY * j)
            if burn is None:
                return None
            samples.append(burn)
        return sum(samples) / SAMPLES

    def warmup(self, view: SourceView, instance: Instance, block: int) -> Slot:
        """The average of the samples on hand (the burn now when there are none), sent as
        every quantile: the baseline with an empty history of changes."""
        last = block - block % SAMPLE_EVERY
        grid = (last - SAMPLE_EVERY * j for j in range(SAMPLES) if last - SAMPLE_EVERY * j >= 0)
        samples = [b for b in (burn_tao(view, instance.netuid, at) for at in grid) if b is not None]
        if not samples:
            now = burn_tao(view, instance.netuid, block)
            samples = [] if now is None else [now]
        if not samples:
            return None
        return Quantiles(values=(sum(samples) / len(samples),) * self.registry.k)

    def manipulation_cost_tao(self, view: SourceView, instance: Instance, block: int) -> float | None:
        """One registration per sample to hold the average up: 24 burns at today's price."""
        burn = burn_tao(view, instance.netuid, block)
        return None if burn is None else SAMPLES * burn
