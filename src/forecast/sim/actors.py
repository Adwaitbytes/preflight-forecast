"""Miner behaviours for the simulator, honest and not. Each is a `Strategy`.

- `Informed`: a miner with a genuine edge. The simulator stands it in by letting it see
  the outcome through noise, the way a better model sees it through better features. Its
  quantiles are calibrated for that noise, so it is honest about what it knows.
- `PointGuess`: lazy. Every quantile at today's value, and no view on prunes.
- `Jitter`: a sybil variant. The public baseline with random distortions, so that across
  many hotkeys one might get lucky.
- `LagCopy`: copies another miner's latest forecast that drand has already opened. The
  freshest it can see is two rounds old, because round r opens one round after C_r.
"""

from __future__ import annotations

import math
import random
from statistics import NormalDist

from ..admission import timelock_field
from ..codec import Prob, Quantiles, Slot, SlotKind, decode
from ..host import HostChain
from ..registry import Registry
from ..sealing import Timelock, TimelockFailed, TimelockNotReady
from ..source import SourceView, block_at_or_before
from ..targets import ContinuousFamily, Instance, TargetFamily, round_layout
from ..targets.base import inverse, transform

_Z = NormalDist()


def _spread(slot: Slot, how: str) -> float:
    """A standard deviation read off a quantile set's outer levels, in g-space."""
    if not isinstance(slot, Quantiles) or len(slot.values) < 2:
        return 0.05
    low, high = transform(slot.values[0], how), transform(slot.values[-1], how)
    return max((high - low) / (2 * 1.645), 1e-3)


class Informed:
    name = "informed"

    def __init__(self, registry: Registry, seed: int, noise: float = 0.35) -> None:
        self.registry = registry
        self.rng = random.Random(seed)
        self.noise = noise

    def forecast(self, family: TargetFamily, view: SourceView, instance: Instance, now: int) -> Slot:
        schedule = self.registry.schedule
        round_id = schedule.round_for_block(now)
        reference = family.reference(view, instance, now)
        if round_id is None:
            return reference
        cutoff = schedule.cutoff(round_id)
        resolve = view.block_at_or_after(view.timestamp(cutoff) + family.spec.horizon_s)
        truth = family.resolve(view, instance, cutoff, resolve)
        if truth is None:
            return reference
        if family.kind is SlotKind.PROB:
            seen = 0.6 if truth else 0.04
            return Prob(p=min(max(seen + self.rng.gauss(0, 0.05), 0.01), 0.99))
        how = family.spec.transform
        sigma = self.noise * _spread(reference, how)
        centre = transform(float(truth), how) + self.rng.gauss(0, sigma)
        return Quantiles(
            values=tuple(
                inverse(centre + sigma * _Z.inv_cdf(tau), how) for tau in self.registry.quantile_levels
            )
        )


class PointGuess:
    name = "point-guess"

    def forecast(self, family: TargetFamily, view: SourceView, instance: Instance, now: int) -> Slot:
        if not isinstance(family, ContinuousFamily):
            return None
        value = family.quantity(view, instance, now)
        if value is None:
            return None
        return Quantiles(values=(value,) * family.registry.k)


class Jitter:
    name = "jitter"

    def __init__(self, seed: int, shift: float = 0.6, stretch: float = 0.5) -> None:
        self.rng = random.Random(seed)
        self.shift = shift
        self.stretch = stretch

    def forecast(self, family: TargetFamily, view: SourceView, instance: Instance, now: int) -> Slot:
        base = family.reference(view, instance, now)
        if isinstance(base, Prob):
            return Prob(p=min(max(base.p * math.exp(self.rng.gauss(0, self.stretch)), 0.01), 0.99))
        if not isinstance(base, Quantiles):
            return base
        how = family.spec.transform
        g = [transform(v, how) for v in base.values]
        mid = g[len(g) // 2]
        offset = self.rng.gauss(0, self.shift) * _spread(base, how)
        scale = math.exp(self.rng.gauss(0, self.stretch))
        return Quantiles(values=tuple(inverse(mid + offset + scale * (v - mid), how) for v in g))


class LagCopy:
    """Copies `target`'s newest opened payload, slot by slot where the instance repeats."""

    name = "lag-copy"

    def __init__(
        self,
        target: str,
        *,
        registry: Registry,
        families: list[TargetFamily],
        host: HostChain,
        netuid: int,
        timelock: Timelock,
    ) -> None:
        self.target = target
        self.registry = registry
        self.families = families
        self.host = host
        self.netuid = netuid
        self.timelock = timelock
        self._copied: dict[int, dict[str, Slot]] = {}
        self.source_round: int | None = None

    def _opened(self, round_id: int, view: SourceView) -> dict[str, Slot] | None:
        if round_id in self._copied:
            return self._copied[round_id]
        schedule = self.registry.schedule
        cutoff = schedule.cutoff(round_id)
        raw = next((c for c in self.host.commitments(self.netuid, cutoff) if c.hotkey == self.target), None)
        if raw is None or not schedule.open(round_id) < raw.block <= cutoff:
            return None
        field = timelock_field(raw.fields)
        if field is None:
            return None
        try:
            plaintext = self.timelock.open(*field)
        except (TimelockNotReady, TimelockFailed):
            return None
        source_open = block_at_or_before(view, self.host.timestamp(schedule.open(round_id)))
        layout = round_layout(self.families, view, source_open)
        payload = decode(plaintext, [item.family.kind for item in layout], self.registry.k)
        slots = {item.instance.key: slot for item, slot in zip(layout, payload.slots, strict=True)}
        self._copied[round_id] = slots
        return slots

    def forecast(self, family: TargetFamily, view: SourceView, instance: Instance, now: int) -> Slot:
        current = self.registry.schedule.round_for_block(now) or 0
        for back in range(1, 4):
            slots = self._opened(current - back, view) if current - back >= 1 else None
            if slots is not None and instance.key in slots:
                self.source_round = current - back
                return slots[instance.key]
        return None
