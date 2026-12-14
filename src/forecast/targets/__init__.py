"""Target families as plugins, chosen by name in the registry."""

from __future__ import annotations

from dataclasses import dataclass

from ..registry import FamilySpec, Registry
from ..source import SourceView
from .base import ContinuousFamily, Instance, ProbabilityFamily, TargetFamily, Truth
from .burn import BurnAverage
from .pay import PayPerSeat
from .prune import Prune

PLUGINS: dict[str, type[TargetFamily]] = {
    "burn_avg": BurnAverage,
    "pay_per_seat": PayPerSeat,
    "prune": Prune,
}


def build_family(spec: FamilySpec, registry: Registry, exclude: frozenset[int]) -> TargetFamily:
    return PLUGINS[spec.family](spec, registry, exclude)


def build_families(registry: Registry, exclude: frozenset[int]) -> list[TargetFamily]:
    """The enabled families, in registry order: that order is the payload's slot order."""
    return [build_family(spec, registry, exclude) for spec in registry.enabled]


@dataclass(frozen=True)
class Slotted:
    family: TargetFamily
    instance: Instance
    slot: int


def round_layout(families: list[TargetFamily], view: SourceView, source_open: int) -> list[Slotted]:
    """Every admitted instance of a round, numbered in payload slot order: families in
    registry order, instances in each family's order. Miners and validators both call
    this on the same block, so they agree on what slot n means without saying it."""
    out: list[Slotted] = []
    for family in families:
        drawn = family.instances(view, source_open)
        in_window = family.registry.window_rounds * len(drawn)
        for instance in drawn:
            if family.admit(view, instance, source_open, in_window):
                out.append(Slotted(family, instance, len(out)))
    return out


__all__ = [
    "PLUGINS",
    "BurnAverage",
    "ContinuousFamily",
    "Instance",
    "PayPerSeat",
    "ProbabilityFamily",
    "Prune",
    "Slotted",
    "TargetFamily",
    "Truth",
    "build_families",
    "round_layout",
]
