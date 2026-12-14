"""pay_per_seat: what a typical paid miner seat on a subnet earns per day, in TAO.

    y(T) = median over paid miner UIDs (no validator permit, emission > 0) of
           emission per epoch (alpha) * moving price (TAO per alpha) * epochs per day

A median over seats (section 5.9, defence 2): it moves only when many seats move, so one
operator re-weighting or flooding a few seats barely shifts it. A subnet with no paid
miner seat at T has no pay to forecast, and the instance is void.
"""

from __future__ import annotations

from statistics import median

from ..source import BLOCKS_PER_DAY, RAO_PER_TAO, SourceView, SubnetNeurons, universe
from .base import ContinuousFamily, Instance, burn_tao


def paid_miner_emissions(state: SubnetNeurons) -> list[float]:
    return [n.emission_rao for n in state.neurons if not n.validator_permit and n.emission_rao > 0]


class PayPerSeat(ContinuousFamily):
    def instances(self, view: SourceView, open_block: int) -> list[Instance]:
        return [
            Instance(family_id=self.id, key=f"sn{netuid}", netuid=netuid)
            for netuid in universe(view, open_block, self.spec.subnets, self.exclude)
        ]

    def _quantity(self, view: SourceView, instance: Instance, block: int) -> float | None:
        state = view.neurons(instance.netuid, block)
        if state is None or state.price_tao <= 0:
            return None
        paid = paid_miner_emissions(state)
        if not paid:
            return None
        epochs_per_day = BLOCKS_PER_DAY / (state.tempo + 1)
        return median(paid) / RAO_PER_TAO * state.price_tao * epochs_per_day

    def manipulation_cost_tao(self, view: SourceView, instance: Instance, block: int) -> float | None:
        """Moving a median means moving half the paid seats: a burn for each."""
        burn = burn_tao(view, instance.netuid, block)
        state = view.neurons(instance.netuid, block)
        if burn is None or state is None:
            return None
        return burn * max(1, (len(paid_miner_emissions(state)) + 1) // 2)
