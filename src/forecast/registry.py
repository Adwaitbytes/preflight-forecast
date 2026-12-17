"""The target registry: which families run, their weights, and every protocol constant.

A versioned JSON file (`registry/*.json`). Its SHA-256 over the exact file bytes is what
the owner commits on chain and what every payload's bind tag folds in, so a miner and a
validator using different files simply fail to match, rather than score each other
against different rules. Families are switched on and off here; the backtest decides which.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from itertools import pairwise
from pathlib import Path
from typing import Annotated, Literal

from pydantic import Field, ValidationError, model_validator

from .codec import SlotKind
from .protocol import Model, QuantileLevel, TargetId
from .rounds import RoundSchedule

FamilyName = Literal["burn_avg", "pay_per_seat", "prune"]
# How a prune family picks its subnets: the most pool TAO, or the most recent registrations
Selection = Literal["pool", "churn"]
Transform = Literal["log", "identity"]
PositiveFloat = Annotated[float, Field(gt=0.0, allow_inf_nan=False)]
NonNegativeFloat = Annotated[float, Field(ge=0.0, allow_inf_nan=False)]
Share = Annotated[float, Field(ge=0.0, le=1.0)]

FAMILY_KINDS: dict[str, SlotKind] = {
    "burn_avg": SlotKind.QUANTILE,
    "pay_per_seat": SlotKind.QUANTILE,
    "prune": SlotKind.PROB,
}


class RegistryError(ValueError):
    pass


class FamilySpec(Model):
    id: TargetId
    family: FamilyName
    enabled: bool = True
    weight: PositiveFloat
    horizon_s: Annotated[int, Field(gt=0)]
    transform: Transform = "log"
    subnets: Annotated[int, Field(ge=1, le=64)] = 8
    # prune only: how many UIDs per subnet, lowest emission first among non-immune ones
    per_subnet: Annotated[int, Field(ge=1, le=32)] = 1
    # prune only: "churn" ranks full subnets by the UIDs registered over the last
    # `churn_days` (only subnets with at least one), among the `candidates` with the most
    # pool TAO, so instances sit where seats actually change hands
    select: Selection = "pool"
    candidates: Annotated[int, Field(ge=1, le=256)] = 32
    churn_days: PositiveFloat = 1.0
    # eps_k of section 4.3: a floor on the baseline loss sum, in the family's loss units
    eps: PositiveFloat = 1e-6
    # L_max / Lbar_b of section 5.9: the worst single-instance loss over the baseline's
    # typical loss. It sizes the manipulation bound; the backtest calibrates it.
    max_loss_ratio: PositiveFloat = 10.0
    # prob families: the typical per-instance baseline loss Lbar_b (the backtest's
    # base-rate Brier). With it, the manipulation bound is the marginal gain of forcing one
    # outcome from the honest probability q, not the worst case L_max (section 5.9).
    baseline_loss: PositiveFloat | None = None

    @property
    def kind(self) -> SlotKind:
        return FAMILY_KINDS[self.family]

    @property
    def is_daily(self) -> bool:
        """1-day families count toward burn-in (section 4.6)."""
        return self.horizon_s <= 86_400


class NearDuplicate(Model):
    tolerance: PositiveFloat = 1e-3
    slot_share: Share = 0.95
    round_share: Share = 0.5


class Registry(Model):
    version: Annotated[int, Field(ge=1)]
    name: str
    genesis_block: Annotated[int, Field(ge=0)]
    delta_blocks: Annotated[int, Field(gt=0)]
    block_seconds: PositiveFloat = 12.0
    quantile_levels: Annotated[tuple[QuantileLevel, ...], Field(min_length=1, max_length=9)]
    window_rounds: Annotated[int, Field(ge=1)] = 14
    n_min: Annotated[int, Field(ge=1)] = 5
    s_min: NonNegativeFloat = 0.005
    z: NonNegativeFloat = 1.0
    beta: PositiveFloat = 20.0
    kappa: NonNegativeFloat = 3.0
    coverage_min: Share = 0.8
    abstain_multiplier: PositiveFloat = 2.0
    history_days: PositiveFloat = 30.0
    finality_blocks: Annotated[int, Field(ge=0)] = 32
    # Miner emission per round on the host subnet, in TAO, for the manipulation bound of
    # section 5.9. Zero on testnet, where emission is worthless and the bound never binds.
    e_round_tao: NonNegativeFloat = 0.0
    # How fast a miner's weight share moves with its skill: d(weight)/dS. A BETA softmax
    # moves at most BETA / 4 (two miners tied), the default; scripts/manipulation_gain.py
    # measures it against realistic fields.
    gain_slope: PositiveFloat | None = None
    # The share of each round's admitted instances of a family that is scored, chosen by
    # the drand beacon at the resolve block, so nobody knows the subset while it can act.
    score_share: Annotated[float, Field(gt=0.0, le=1.0)] = 1.0
    near_duplicate: NearDuplicate = NearDuplicate()
    families: Annotated[tuple[FamilySpec, ...], Field(min_length=1)]

    @model_validator(mode="after")
    def _consistent(self) -> Registry:
        levels = self.quantile_levels
        if any(b <= a for a, b in pairwise(levels)):
            raise ValueError("quantile levels must be strictly increasing")
        ids = [f.id for f in self.families]
        if len(set(ids)) != len(ids):
            raise ValueError("family ids must be unique")
        if not any(f.enabled for f in self.families):
            raise ValueError("at least one family must be enabled")
        return self

    @property
    def enabled(self) -> tuple[FamilySpec, ...]:
        return tuple(f for f in self.families if f.enabled)

    def omega(self, family_id: str) -> float:
        """The family's share of skill: its weight over the enabled families' total, so
        switching a family off never leaves the weights summing to less than one."""
        total = sum(f.weight for f in self.enabled)
        spec = next((f for f in self.enabled if f.id == family_id), None)
        if spec is None:
            raise RegistryError(f"{family_id!r} is not an enabled family")
        return spec.weight / total

    @property
    def k(self) -> int:
        return len(self.quantile_levels)

    @property
    def schedule(self) -> RoundSchedule:
        return RoundSchedule(self.genesis_block, self.delta_blocks, self.block_seconds)

    @property
    def history_blocks(self) -> int:
        return round(self.history_days * 86_400 / self.block_seconds)

    @property
    def slope(self) -> float:
        return self.gain_slope if self.gain_slope is not None else self.beta / 4.0

    def horizon_blocks(self, spec: FamilySpec) -> int:
        return round(spec.horizon_s / self.block_seconds)


@dataclass(frozen=True)
class LoadedRegistry:
    registry: Registry
    sha256: bytes
    path: Path | None = None

    @property
    def hex(self) -> str:
        return self.sha256.hex()


def parse_registry(raw: bytes, path: Path | None = None) -> LoadedRegistry:
    try:
        registry = Registry.model_validate_json(raw)
    except ValidationError as error:
        raise RegistryError(f"invalid registry{f' {path}' if path else ''}: {error}") from error
    return LoadedRegistry(registry=registry, sha256=hashlib.sha256(raw).digest(), path=path)


def load_registry(path: Path) -> LoadedRegistry:
    try:
        raw = path.read_bytes()
    except OSError as error:
        raise RegistryError(f"cannot read registry {path}: {error}") from error
    return parse_registry(raw, path)
