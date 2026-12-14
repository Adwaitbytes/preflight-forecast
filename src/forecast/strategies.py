"""Forecasting strategies a miner can plug in.

- `persistence`: the public baseline B1, computed exactly as validators do. Its expected
  skill is zero by construction; it is the smoke test and the floor (section 6.2).
- `lag-copy`: a deliberate copier for the demo. It copies another miner's newest forecast
  that drand has already opened. The freshest it can see is two rounds old, because round
  r opens one embargo (one round) after C_r, so it cannot copy the round in progress.
- `trend`: a small statistical model a miner could actually run. For continuous targets it
  fits an AR(1) on the horizon-length changes (does a rise tend to continue or revert?)
  and puts empirical quantiles of the fitted residuals around that centre. For prune it
  shrinks each subnet's own prune rate toward the pooled bucket rate. Whether it beats the
  baseline is an empirical question the backtest and the simulator answer, not a promise.
"""

from __future__ import annotations

import math
from typing import Protocol

from .admission import timelock_field
from .codec import Prob, Quantiles, Slot, decode
from .host import HostChain
from .registry import Registry
from .scoring import empirical_quantile
from .sealing import Timelock, TimelockFailed, TimelockNotReady
from .source import SourceView, block_at_or_before
from .targets import ContinuousFamily, Instance, Prune, TargetFamily, round_layout
from .targets.base import inverse, transform


class Strategy(Protocol):
    name: str

    def forecast(self, family: TargetFamily, view: SourceView, instance: Instance, now: int) -> Slot:
        """A forecast from what the source chain shows at block `now`; None abstains."""
        ...


class Persistence:
    name = "persistence"

    def forecast(self, family: TargetFamily, view: SourceView, instance: Instance, now: int) -> Slot:
        return family.reference(view, instance, now)


class Trend:
    """AR(1) on horizon changes plus residual quantiles; subnet-level prune rates."""

    name = "trend"

    def __init__(self, recent_days: float = 14.0, shrink_rounds: float = 8.0, prior_weight: float = 6.0) -> None:
        self.recent_days = recent_days
        self.shrink_rounds = shrink_rounds  # pseudo-observations pulling the AR slope to 0
        self.prior_weight = prior_weight  # pseudo-observations of the pooled prune rate

    def forecast(self, family: TargetFamily, view: SourceView, instance: Instance, now: int) -> Slot:
        if isinstance(family, ContinuousFamily):
            return self._continuous(family, view, instance, now)
        if isinstance(family, Prune):
            return self._prune(family, view, instance, now)
        return family.reference(view, instance, now)

    def _continuous(self, family: ContinuousFamily, view: SourceView, instance: Instance, now: int) -> Slot:
        how = family.spec.transform
        y_now = family.quantity(view, instance, now)
        if y_now is None:
            return None
        h = family.horizon_blocks
        step = family.registry.delta_blocks
        samples = max(2, round(self.recent_days * 86_400 / family.registry.block_seconds) // step)
        # pairs (previous h-change, following h-change), every one known by `now`
        pairs: list[tuple[float, float]] = []
        for j in range(samples):
            t = now - j * step
            if t - 2 * h < 0:
                break
            values = [family.quantity(view, instance, t - m * h) for m in range(3)]
            if any(v is None for v in values):
                continue
            g = [transform(v, how) for v in values if v is not None]
            pairs.append((g[1] - g[2], g[0] - g[1]))
        last = family.quantity(view, instance, now - h)
        if len(pairs) < 3 or last is None:
            return family.reference(view, instance, now)
        sxy = math.fsum(x * y for x, y in pairs)
        sxx = math.fsum(x * x for x, _ in pairs)
        scale = sxx / len(pairs)
        slope = sxy / (sxx + self.shrink_rounds * scale) if sxx > 0 else 0.0
        slope = min(max(slope, -1.0), 1.0)
        residuals = [y - slope * x for x, y in pairs]
        z = transform(y_now, how)
        centre = z + slope * (z - transform(last, how))
        return Quantiles(
            values=tuple(
                inverse(centre + empirical_quantile(residuals, tau), how)
                for tau in family.registry.quantile_levels
            )
        )

    def _prune(self, family: Prune, view: SourceView, instance: Instance, now: int) -> Slot:
        history = family.history(view, now)
        pooled = [p for _, bucket, p in history if bucket == instance.bucket]
        own = [p for netuid, bucket, p in history if netuid == instance.netuid and bucket == instance.bucket]
        base = (sum(pooled) + 1) / (len(pooled) + 2)
        rate = (sum(own) + self.prior_weight * base) / (len(own) + self.prior_weight)
        return Prob(p=min(max(rate, 0.01), 0.99))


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


STRATEGIES: dict[str, type[Persistence] | type[Trend]] = {"persistence": Persistence, "trend": Trend}


def build_strategy(name: str) -> Strategy:
    try:
        return STRATEGIES[name]()
    except KeyError:
        raise ValueError(f"unknown strategy {name!r}: use {', '.join(STRATEGIES)}") from None
