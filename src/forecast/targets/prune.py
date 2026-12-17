"""prune: will the hotkey holding a UID lose it within the horizon?

Instances, fixed at O_r: on the full subnets with the most pool TAO (or, with
`select: churn`, the most registrations over the last `churn_days` among the `candidates`
with the most pool TAO), the `per_subnet`
UIDs a new registration replaces first, in the chain's pruning order
(`get_neuron_to_prune`): neither immune nor the owner's, lowest emission first, incentive
then uid breaking ties. Their position in that order is the instance's bucket.

    event = the hotkey that held `uid` at the cutoff no longer holds it at T,
            or re-registered into it after the cutoff

An instance whose UID already changed hands between O_r and the cutoff is void: its
outcome was public before the forecast closed. The baseline B1 is the smoothed rate at
which same-bucket instances were pruned over the trailing history, all of it resolved
before the cutoff.
"""

from __future__ import annotations

import math

from ..codec import Prob, Slot
from ..registry import FamilySpec, Registry
from ..snapshots import grid_blocks
from ..source import BLOCKS_PER_DAY, NeuronState, SourceView, SubnetNeurons, SubnetState, universe
from .base import Instance, ProbabilityFamily, Truth, burn_tao, climatological_rate

# Each burn registration multiplies the subnet's burn by this (the chain's
# burn_increase_mult on the subnets the backtest read).
BURN_INCREASE = 1.26


def _full(state: SubnetState) -> bool:
    return state.full


def prune_order(state: SubnetNeurons, block: int) -> list[NeuronState]:
    """The UIDs a registration at `block` would replace, first one first."""
    return sorted(
        (
            n
            for n in state.neurons
            if not n.is_owner and block - n.block_at_registration >= state.immunity_period
        ),
        key=lambda n: (n.emission_rao, n.incentive, n.uid),
    )


def registrations(state: SubnetNeurons, block: int, window: int) -> int:
    """UIDs whose current holder registered in the `window` blocks up to `block`."""
    return sum(1 for n in state.neurons if 0 <= block - n.block_at_registration < window)


class Prune(ProbabilityFamily):
    def __init__(self, spec: FamilySpec, registry: Registry, exclude: frozenset[int]) -> None:
        super().__init__(spec, registry, exclude)
        self._history: dict[int, list[tuple[int, int, bool]]] = {}

    def subnets(self, view: SourceView, block: int) -> list[int]:
        """The subnets drawn from at `block`, in instance order."""
        if self.spec.select == "pool":
            return universe(view, block, self.spec.subnets, self.exclude, where=_full)
        pool = universe(view, block, self.spec.candidates, self.exclude, where=_full)
        window = round(self.spec.churn_days * BLOCKS_PER_DAY)
        churn: list[tuple[int, int]] = []
        for rank, netuid in enumerate(pool):
            state = view.neurons(netuid, block)
            count = 0 if state is None else registrations(state, block, window)
            if count > 0:
                churn.append((-count, rank))
        return [pool[rank] for _, rank in sorted(churn)[: self.spec.subnets]]

    def instances(self, view: SourceView, open_block: int) -> list[Instance]:
        out: list[Instance] = []
        for netuid in self.subnets(view, open_block):
            state = view.neurons(netuid, open_block)
            if state is None:
                continue
            for rank, neuron in enumerate(prune_order(state, open_block)[: self.spec.per_subnet]):
                out.append(
                    Instance(
                        family_id=self.id,
                        key=f"sn{netuid}/uid{neuron.uid}/{neuron.hotkey}",
                        netuid=netuid,
                        uid=neuron.uid,
                        hotkey=neuron.hotkey,
                        bucket=rank,
                    )
                )
        return out

    def _holds(self, view: SourceView, instance: Instance, block: int, since: int) -> bool | None:
        """Whether the instance's hotkey still holds its UID at `block`, unbroken since `since`."""
        state = view.neurons(instance.netuid, block)
        if state is None or instance.uid is None:
            return None
        holder = state.holder(instance.uid)
        if holder is None:
            return False
        return holder.hotkey == instance.hotkey and holder.block_at_registration <= since

    def outcome(self, view: SourceView, instance: Instance, origin: int) -> bool | None:
        """Whether an instance drawn at `origin` was pruned by origin + horizon."""
        held = self._holds(view, instance, origin + self.horizon_blocks, origin)
        return None if held is None else not held

    def resolve(self, view: SourceView, instance: Instance, cutoff: int, resolve: int) -> Truth | None:
        held_at_cutoff = self._holds(view, instance, cutoff, cutoff)
        if not held_at_cutoff:
            return None  # unknown, or already gone before the forecast closed
        held_at_end = self._holds(view, instance, resolve, cutoff)
        return None if held_at_end is None else not held_at_end

    def outcomes_from(self, view: SourceView, origin: int) -> list[tuple[int, int, bool]]:
        """(netuid, bucket, pruned) for every instance the family would have drawn at
        `origin`, resolved at origin + horizon."""
        if origin not in self._history:
            outcomes: list[tuple[int, int, bool]] = []
            for instance in self.instances(view, origin):
                pruned = self.outcome(view, instance, origin)
                if pruned is not None and instance.bucket is not None:
                    outcomes.append((instance.netuid, instance.bucket, pruned))
            self._history[origin] = outcomes
        return self._history[origin]

    def history(self, view: SourceView, cutoff: int, samples: int | None = None) -> list[tuple[int, int, bool]]:
        """Every outcome over the trailing history that had resolved by `cutoff`.

        Origins sit on a fixed grid of the round length, so every round's baseline reads
        the same blocks, and a validator can record them as the head passes them."""
        step = self.registry.delta_blocks
        count = samples if samples is not None else max(1, self.registry.history_blocks // step)
        latest = cutoff - self.horizon_blocks
        latest -= latest % step
        out: list[tuple[int, int, bool]] = []
        for j in range(count):
            origin = latest - j * step
            if origin < 0:
                break
            out.extend(self.outcomes_from(view, origin))
        return out

    def snapshot_blocks(self, low: int, high: int) -> list[int]:
        """History origins on the round-length grid, and the blocks one horizon later
        where their outcomes are read."""
        step = self.registry.delta_blocks
        return sorted(
            set(grid_blocks(low, high, step)) | set(grid_blocks(low, high, step, self.horizon_blocks))
        )

    def record(self, view: SourceView, block: int) -> None:
        step = self.registry.delta_blocks
        if block % step == 0:
            self.instances(view, block)
        origin = block - self.horizon_blocks
        if origin >= 0 and origin % step == 0:
            self.outcomes_from(view, origin)

    def record_cutoff(self, view: SourceView, instance: Instance, cutoff: int) -> None:
        self._holds(view, instance, cutoff, cutoff)

    def history_complete(self, view: SourceView, cutoff: int) -> bool:
        """Whether every history origin at or after block 0 has outcomes. A validator on
        snapshots lacks the history from before it started recording; until it has a full
        one, its B1 would be the uninformed 0.5 and pay anyone who knows the base rate."""
        step = self.registry.delta_blocks
        count = max(1, self.registry.history_blocks // step)
        latest = cutoff - self.horizon_blocks
        latest -= latest % step
        origins = [latest - j * step for j in range(count) if latest - j * step >= 0]
        return all(self.outcomes_from(view, origin) for origin in origins)

    def reference(self, view: SourceView, instance: Instance, cutoff: int) -> Slot:
        """The smoothed bucket rate; None (the instance is not scored) while the history
        is incomplete."""
        if not self.history_complete(view, cutoff):
            return None
        same = [pruned for _, bucket, pruned in self.history(view, cutoff) if bucket == instance.bucket]
        return climatological_rate(sum(same), len(same))

    def warmup(self, view: SourceView, instance: Instance, block: int) -> Slot:
        """The chain's own rule from state at `block`: the UID at position k in the pruning
        order goes once more than k registrations land, and registrations arrive as a
        Poisson process at the rate of the last day's (counted from the seats held now)."""
        state = view.neurons(instance.netuid, block)
        if state is None or instance.uid is None:
            return None
        me = state.holder(instance.uid)
        if me is None or me.hotkey != instance.hotkey:
            return None
        order = prune_order(state, block)
        position = next((i for i, n in enumerate(order) if n.uid == instance.uid), None)
        if position is None:
            return Prob(p=0.01)  # immune again or the owner's: the chain does not prune it
        recent = sum(1 for n in state.neurons if 0 <= block - n.block_at_registration < BLOCKS_PER_DAY)
        rate = recent * self.horizon_blocks / BLOCKS_PER_DAY
        kept = math.fsum(math.exp(-rate) * rate**i / math.factorial(i) for i in range(position + 1))
        return Prob(p=min(max(1.0 - kept, 0.01), 0.99))

    @property
    def repeats(self) -> int:
        """A UID near the prune line is drawn again every round until it goes, so one
        forced prune settles an instance in every round whose horizon covers it."""
        r = self.registry
        return max(1, min(r.window_rounds, -(-self.horizon_blocks // r.delta_blocks)))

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
        """Also void when the UID itself belongs to an insider: its owner can let it idle
        and forecast its own prune."""
        if super().void_at_resolve(view, instance, cutoff, resolve, insider_coldkeys, since=since):
            return True
        state = view.neurons(instance.netuid, cutoff)
        holder = None if state is None or instance.uid is None else state.holder(instance.uid)
        return holder is not None and holder.hotkey == instance.hotkey and holder.coldkey in insider_coldkeys

    def honest_probability(self, view: SourceView, instance: Instance, block: int) -> float | None:
        """B1 at the open: the trailing prune rate of the instance's rank."""
        b1 = self.reference(view, instance, block)
        return b1.p if isinstance(b1, Prob) else None

    def manipulation_cost_tao(self, view: SourceView, instance: Instance, block: int) -> float | None:
        """The cheapest way to force the UID at prune rank k out: k + 1 registrations, each
        replacing the weakest non-immune UID (the attacker's own new UIDs are immune), each
        raising the burn by `BURN_INCREASE`. UIDs leaving immunity can only add to it."""
        burn = burn_tao(view, instance.netuid, block)
        if burn is None:
            return None
        rank = instance.bucket or 0
        return burn * math.fsum(BURN_INCREASE**i for i in range(rank + 1))
