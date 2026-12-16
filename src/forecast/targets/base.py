"""The `TargetFamily` interface every forecast target implements.

A family answers five questions, all from a `SourceView` at blocks fixed by the round:

- `instances`: what to forecast this round, fixed at the open block O_r;
- `admit`: whether an instance survives the manipulation bound (section 5.9, defence 1);
- `reference`: the public baseline B1 from state at the cutoff (section 4.2);
- `resolve`: the ground truth at the resolve block T, or None to void the instance;
- `void_at_resolve`: the insider tripwire (section 5.9, defence 3).

Plugins are pure functions of the view, so a validator restarting from scratch, a
second validator, and the simulator all compute the same instances, baselines and truths.
"""

from __future__ import annotations

import math
from abc import ABC, abstractmethod
from dataclasses import dataclass

from ..codec import Prob, Quantiles, Slot, SlotKind
from ..registry import FamilySpec, Registry
from ..scoring import empirical_quantile
from ..snapshots import grid_blocks
from ..source import RAO_PER_TAO, SourceView

LOG_FLOOR = 1e-9
# Source blocks every family records at as the head passes them (snapshots.py): the burn
# day-average samples on this grid, and every registry's round length is a multiple of it.
SNAPSHOT_GRID = 300

type Truth = float | bool


@dataclass(frozen=True)
class Instance:
    """One slot of a round. `key` is stable across rounds, so the lagged ensemble (B2)
    can find the same question a round earlier."""

    family_id: str
    key: str
    netuid: int
    uid: int | None = None
    hotkey: str | None = None
    bucket: int | None = None


def transform(value: float, kind: str) -> float:
    return math.log(max(value, LOG_FLOOR)) if kind == "log" else value


def inverse(value: float, kind: str) -> float:
    return math.exp(value) if kind == "log" else value


class TargetFamily(ABC):
    def __init__(self, spec: FamilySpec, registry: Registry, exclude: frozenset[int]) -> None:
        self.spec = spec
        self.registry = registry
        # Always holds the host netuid: its own burn and prunes are its participants' to move.
        self.exclude = exclude

    @property
    def id(self) -> str:
        return self.spec.id

    @property
    @abstractmethod
    def kind(self) -> SlotKind: ...

    @property
    def horizon_blocks(self) -> int:
        return self.registry.horizon_blocks(self.spec)

    @abstractmethod
    def instances(self, view: SourceView, open_block: int) -> list[Instance]:
        """The instance set of a round, in slot order, from state at O_r."""

    @abstractmethod
    def resolve(self, view: SourceView, instance: Instance, cutoff: int, resolve: int) -> Truth | None:
        """Ground truth at `resolve`; None voids the instance for every miner."""

    @abstractmethod
    def reference(self, view: SourceView, instance: Instance, cutoff: int) -> Slot:
        """Baseline B1 from state at the cutoff; None when there is no state to build it."""

    @abstractmethod
    def manipulation_cost_tao(self, view: SourceView, instance: Instance, block: int) -> float | None:
        """The cheapest way to force this instance's outcome, in TAO; None if unknown."""

    def persistence(self, view: SourceView, instance: Instance, cutoff: int) -> float | None:
        """g(y_C) for continuous families, used to move B2 forward a round. None for prob."""
        del view, instance, cutoff
        return None

    def warmup(self, view: SourceView, instance: Instance, block: int) -> Slot:
        """A forecast from state at `block` alone, for a miner whose snapshots do not yet
        hold the history the baseline needs. None when even that state is missing."""
        del view, instance, block
        return None

    # --- snapshots (validator-owned state, no archive) -----------------------------------

    def snapshot_blocks(self, low: int, high: int) -> list[int]:
        """The source blocks in [low, high] whose state this family will read later, so a
        validator on a lite node must record them while they are at the head."""
        return grid_blocks(low, high, SNAPSHOT_GRID)

    def record(self, view: SourceView, block: int) -> None:
        """Read, through a recording view, what this family needs from `block`."""
        self.instances(view, block)

    def record_cutoff(self, view: SourceView, instance: Instance, cutoff: int) -> None:
        """Read what resolving `instance` will need from the cutoff block, which is long
        out of a lite node's state window by the time the horizon ends."""
        self.persistence(view, instance, cutoff)

    # --- section 5.9 ---------------------------------------------------------------------

    @property
    def repeats(self) -> int:
        """How many instances one forced outcome can settle at once: 1 unless the same
        question is drawn again in later rounds while its horizon is still open."""
        return 1

    def gain_bound_tao(self, instances_in_window: int, honest: float | None = None) -> float:
        """The most extra emission a miner could earn from forcing one outcome (section
        5.9, defence 1): repeats * W * E_round * slope * dS, where dS is the skill one
        instance can add over `n` instances in the window.

        With the family's `baseline_loss` set, dS is the marginal gain in skill over the
        other miners from forcing a probability instance whose honest probability is q
        (`honest`): the forcer's expected Brier loss falls by up to q(1 - q), and every
        honest competitor's rises by up to (1 - q), so the gap moves by up to 1 - q^2 and
        dS = omega * (1 - q^2) / (n * Lbar_b). scripts/manipulation_gain.py checks this
        against the engine. A random scoring subset (`score_share`) does not lower it: an
        instance is scored with probability m / N and then counts N / m times as much.
        Otherwise the worst case dS = omega * min(2, max_loss_ratio / n)."""
        r = self.registry
        n = max(1, instances_in_window)
        if self.spec.baseline_loss is not None and self.kind is SlotKind.PROB:
            q = 0.5 if honest is None else min(max(honest, 0.0), 1.0)
            ds = r.omega(self.id) * (1.0 - q * q) / (n * self.spec.baseline_loss)
        else:
            ds = r.omega(self.id) * min(2.0, self.spec.max_loss_ratio / n)
        return self.repeats * r.window_rounds * r.e_round_tao * r.slope * ds

    def honest_probability(self, view: SourceView, instance: Instance, block: int) -> float | None:
        """The public estimate of the outcome at `block`, for the marginal gain."""
        del view, instance, block
        return None

    def admit(self, view: SourceView, instance: Instance, open_block: int, instances_in_window: int) -> bool:
        """A3: C_manip >= KAPPA * Gain. An instance whose cost cannot be read is dropped."""
        if self.registry.e_round_tao == 0.0:
            return True
        honest = self.honest_probability(view, instance, open_block)
        gain = self.gain_bound_tao(instances_in_window, honest)
        cost = self.manipulation_cost_tao(view, instance, open_block)
        return cost is not None and cost >= self.registry.kappa * gain

    def void_at_resolve(
        self,
        view: SourceView,
        instance: Instance,
        cutoff: int,
        resolve: int,
        insider_coldkeys: frozenset[str],
        *,
        since: int | None = None,
    ) -> bool:
        """True when a coldkey that holds a UID on the host subnet registered on the target
        subnet during (since, T], where `since` is the round's open (the instance set is
        public from then) and defaults to the cutoff. A tripwire only: fresh coldkeys
        evade it, which is why the cost bound (`admit`) has to hold on its own."""
        if not insider_coldkeys:
            return False
        state = view.neurons(instance.netuid, resolve)
        if state is None:
            return False
        start = cutoff if since is None else min(since, cutoff)
        return any(
            start < n.block_at_registration <= resolve and n.coldkey in insider_coldkeys
            for n in state.neurons
        )


class ContinuousFamily(TargetFamily):
    """A quantity forecast as quantiles, with persistence-quantile baseline B1."""

    def __init__(self, spec: FamilySpec, registry: Registry, exclude: frozenset[int]) -> None:
        super().__init__(spec, registry, exclude)
        self._memo: dict[tuple[str, int], float | None] = {}

    @property
    def kind(self) -> SlotKind:
        return SlotKind.QUANTILE

    @abstractmethod
    def _quantity(self, view: SourceView, instance: Instance, block: int) -> float | None:
        """The family's quantity y at `block`, in its natural unit (TAO, TAO per day)."""

    def quantity(self, view: SourceView, instance: Instance, block: int) -> float | None:
        key = (instance.key, block)
        if key not in self._memo:
            self._memo[key] = self._quantity(view, instance, block)
        return self._memo[key]

    def resolve(self, view: SourceView, instance: Instance, cutoff: int, resolve: int) -> Truth | None:
        del cutoff
        return self.quantity(view, instance, resolve)

    def persistence(self, view: SourceView, instance: Instance, cutoff: int) -> float | None:
        y = self.quantity(view, instance, cutoff)
        return None if y is None else transform(y, self.spec.transform)

    def history_changes(self, view: SourceView, instance: Instance, cutoff: int) -> list[float]:
        """D: changes g(y_t) - g(y_{t-h}), sampled once per round length over the trailing
        history, every t at or before the cutoff (section 4.2)."""
        step = self.registry.delta_blocks
        h = self.horizon_blocks
        samples = max(1, self.registry.history_blocks // step)
        changes: list[float] = []
        for j in range(samples):
            t = cutoff - j * step
            if t - h < 0:
                break
            now, then = self.quantity(view, instance, t), self.quantity(view, instance, t - h)
            if now is None or then is None:
                continue
            changes.append(transform(now, self.spec.transform) - transform(then, self.spec.transform))
        return changes

    def reference(self, view: SourceView, instance: Instance, cutoff: int) -> Slot:
        """B1: b_k = g^-1(g(y_C) + Q_tau_k(D))."""
        z = self.persistence(view, instance, cutoff)
        if z is None:
            return None
        changes = self.history_changes(view, instance, cutoff) or [0.0]
        return Quantiles(
            values=tuple(
                inverse(z + empirical_quantile(changes, tau), self.spec.transform)
                for tau in self.registry.quantile_levels
            )
        )


class ProbabilityFamily(TargetFamily):
    @property
    def kind(self) -> SlotKind:
        return SlotKind.PROB


def climatological_rate(events: int, total: int) -> Prob:
    """b = clip((events + 1) / (n + 2), 0.01, 0.99): Laplace-smoothed, never certain."""
    return Prob(p=min(max((events + 1) / (total + 2), 0.01), 0.99))


def burn_tao(view: SourceView, netuid: int, block: int) -> float | None:
    burn = view.burn(netuid, block)
    return None if burn is None else burn / RAO_PER_TAO
