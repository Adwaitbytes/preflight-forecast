"""The target-manipulation attacker of MECHANISM.md section 5.9, for the simulator.

`ForcedSource` lets an actor change the source chain the way a registration does: from a
block on, a UID on a target subnet belongs to a fresh hotkey and coldkey (so the insider
void cannot see it). `Forcer` wraps an honest strategy and is rational: on a prune instance
whose forcing cost (the escalating burn `manipulation_cost_tao` prices) is below what it
expects forcing to earn (`gain`), it registers just after the cutoff to force the prune,
pays the burn, and forecasts 1.0. Everything else it forecasts honestly.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field

from ..codec import Prob, Slot
from ..registry import Registry
from ..source import SourceView, SubnetNeurons, SubnetState
from ..strategies import Strategy
from ..targets import Instance, Prune, TargetFamily
from .worlds import fake_hotkey


@dataclass
class Forcing:
    block: int
    victim: str
    hotkey: str
    coldkey: str


class ForcedSource:
    def __init__(self, inner: SourceView) -> None:
        self.inner = inner
        self.forced: dict[tuple[int, int, str], Forcing] = {}

    def force(self, netuid: int, uid: int, victim: str, block: int) -> bool:
        """From `block` on, `victim`'s seat at `uid` belongs to fresh keys. False when that
        victim was already forced out."""
        if (netuid, uid, victim) in self.forced:
            return False
        n = len(self.forced)
        self.forced[(netuid, uid, victim)] = Forcing(
            block, victim, fake_hotkey("forced", n), fake_hotkey("forced-ck", n)
        )
        return True

    def head(self) -> int:
        return self.inner.head()

    def timestamp(self, block: int) -> float:
        return self.inner.timestamp(block)

    def block_at_or_after(self, timestamp: float) -> int:
        return self.inner.block_at_or_after(timestamp)

    def subnets(self, block: int) -> Mapping[int, SubnetState] | None:
        return self.inner.subnets(block)

    def burn(self, netuid: int, block: int) -> int | None:
        return self.inner.burn(netuid, block)

    def neurons(self, netuid: int, block: int) -> SubnetNeurons | None:
        state = self.inner.neurons(netuid, block)
        if state is None:
            return None
        swaps = {(uid, victim): f for (n, uid, victim), f in self.forced.items() if n == netuid and f.block <= block}
        if not swaps:
            return state
        rows = []
        for neuron in state.neurons:
            # A forced seat can itself be forced again: follow the chain.
            while (forcing := swaps.get((neuron.uid, neuron.hotkey))) is not None:
                neuron = dataclasses.replace(
                    neuron,
                    hotkey=forcing.hotkey,
                    coldkey=forcing.coldkey,
                    block_at_registration=forcing.block,
                    emission_rao=0.0,
                    incentive=0.0,
                )
            rows.append(neuron)
        return dataclasses.replace(state, neurons=tuple(rows))


@dataclass
class Ledger:
    burned_tao: float = 0.0
    forced: int = 0
    seen: set[tuple[int, int, str]] = field(default_factory=set[tuple[int, int, str]])


class Forcer:
    name = "forcer"

    def __init__(
        self,
        honest: Strategy,
        world: ForcedSource,
        registry: Registry,
        ledger: Ledger,
        gain: Callable[[TargetFamily, SourceView, Instance, int], float],
        *,
        force: bool = True,
    ) -> None:
        self.honest = honest
        self.world = world
        self.schedule = registry.schedule
        self.ledger = ledger
        self.force = force
        self.gain = gain

    def forecast(self, family: TargetFamily, view: SourceView, instance: Instance, now: int) -> Slot:
        if (
            not self.force
            or not isinstance(family, Prune)
            or instance.uid is None
            or instance.hotkey is None
        ):
            return self.honest.forecast(family, view, instance, now)
        key = (instance.netuid, instance.uid, instance.hotkey)
        if key not in self.ledger.seen:
            round_id = self.schedule.round_for_block(now)
            cost = family.manipulation_cost_tao(view, instance, now)
            if round_id is None or cost is None or cost >= self.gain(family, view, instance, now):
                return self.honest.forecast(family, view, instance, now)
            # Registered right after the cutoff, so the seat is still held when the round
            # closes and lost before every horizon of this round ends.
            self.world.force(instance.netuid, instance.uid, instance.hotkey, self.schedule.cutoff(round_id) + 1)
            self.ledger.burned_tao += cost
            self.ledger.forced += 1
            self.ledger.seen.add(key)
        return Prob(p=1.0)
