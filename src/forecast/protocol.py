"""The data every miner, validator and tool exchanges.

Each model refuses to construct in a state the mechanism cannot score: quantile levels out
of order, a probability above one, a round whose cutoff falls after its resolution. A value
that exists has already passed those checks, so scoring and sealing never re-validate.
Targets, forecasts and resolutions are unions tagged by `kind`, so a binary forecast cannot
carry quantiles and a continuous one cannot carry a probability.
"""

from __future__ import annotations

from enum import StrEnum
from itertools import pairwise
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

# Strict mode keeps "1" from passing as 1 and 1 from passing as True in revealed payloads,
# which arrive from miners and are hostile until proven otherwise.
_CONFIG = ConfigDict(frozen=True, extra="forbid", strict=True)

MAX_QUANTILES = 99
MAX_FORECASTS_PER_PAYLOAD = 64

TargetId = Annotated[str, Field(pattern=r"^[a-z0-9][a-z0-9_.-]{0,63}$")]
# SS58 is base58 (no 0, O, I or l); substrate addresses are 46 to 48 characters.
Hotkey = Annotated[str, Field(pattern=r"^[1-9A-HJ-NP-Za-km-z]{46,48}$")]
Block = Annotated[int, Field(ge=0)]
NetUid = Annotated[int, Field(ge=0, le=65_535)]
RoundId = Annotated[int, Field(ge=0, lt=2**64)]
QuantileLevel = Annotated[float, Field(gt=0.0, lt=1.0)]
FiniteFloat = Annotated[float, Field(allow_inf_nan=False)]
Probability = Annotated[float, Field(ge=0.0, le=1.0, allow_inf_nan=False)]
Sha256Hex = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]


class Model(BaseModel):
    model_config = _CONFIG


class ContinuousTarget(Model):
    """A quantity forecast as quantiles at fixed levels, such as the burn in rao."""

    kind: Literal["continuous"] = "continuous"
    id: TargetId
    netuid: NetUid
    horizon_blocks: Annotated[int, Field(gt=0)]
    quantile_levels: Annotated[tuple[QuantileLevel, ...], Field(min_length=1, max_length=MAX_QUANTILES)]

    @model_validator(mode="after")
    def _levels_increase(self) -> ContinuousTarget:
        levels = self.quantile_levels
        if any(b <= a for a, b in pairwise(levels)):
            raise ValueError("quantile levels must be strictly increasing")
        return self


class BinaryTarget(Model):
    """An event forecast as a probability, such as a UID being pruned within the horizon."""

    kind: Literal["binary"] = "binary"
    id: TargetId
    netuid: NetUid
    horizon_blocks: Annotated[int, Field(gt=0)]


type Target = Annotated[ContinuousTarget | BinaryTarget, Field(discriminator="kind")]


class RoundPhase(StrEnum):
    PENDING = "pending"
    OPEN = "open"
    REVEAL = "reveal"
    RESOLVABLE = "resolvable"


class Round(Model):
    """Commitments are accepted in [open, cutoff), reveals in [cutoff, resolve), and scoring
    reads the chain at resolve. A reveal before cutoff would let late committers copy it."""

    id: RoundId
    open_block: Block
    cutoff_block: Block
    resolve_block: Block

    @model_validator(mode="after")
    def _ordered(self) -> Round:
        if not self.open_block < self.cutoff_block < self.resolve_block:
            raise ValueError("a round needs open_block < cutoff_block < resolve_block")
        return self

    def phase(self, block: int) -> RoundPhase:
        if block < self.open_block:
            return RoundPhase.PENDING
        if block < self.cutoff_block:
            return RoundPhase.OPEN
        if block < self.resolve_block:
            return RoundPhase.REVEAL
        return RoundPhase.RESOLVABLE


class QuantileForecast(Model):
    kind: Literal["continuous"] = "continuous"
    target_id: TargetId
    values: Annotated[tuple[FiniteFloat, ...], Field(min_length=1, max_length=MAX_QUANTILES)]

    @model_validator(mode="after")
    def _non_decreasing(self) -> QuantileForecast:
        # Crossed quantiles describe no distribution; equal ones are a legitimate point mass.
        if any(b < a for a, b in zip(self.values, self.values[1:], strict=False)):
            raise ValueError("quantile values must be non-decreasing")
        return self


class ProbabilityForecast(Model):
    kind: Literal["binary"] = "binary"
    target_id: TargetId
    probability: Probability


type Forecast = Annotated[QuantileForecast | ProbabilityForecast, Field(discriminator="kind")]


class ForecastPayload(Model):
    """What a miner seals for one round: at most one forecast per target."""

    forecasts: Annotated[tuple[Forecast, ...], Field(min_length=1, max_length=MAX_FORECASTS_PER_PAYLOAD)]

    @model_validator(mode="after")
    def _one_per_target(self) -> ForecastPayload:
        ids = [forecast.target_id for forecast in self.forecasts]
        if len(set(ids)) != len(ids):
            raise ValueError("a payload may hold one forecast per target")
        return self

    def for_target(self, target_id: str) -> QuantileForecast | ProbabilityForecast | None:
        return next((f for f in self.forecasts if f.target_id == target_id), None)


class Commitment(Model):
    """Posted before cutoff. Only the digest is public; the payload stays with the miner."""

    hotkey: Hotkey
    round_id: RoundId
    digest: Sha256Hex
    block: Block


class Reveal(Model):
    hotkey: Hotkey
    round_id: RoundId
    salt: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
    payload: ForecastPayload


class ContinuousResolution(Model):
    kind: Literal["continuous"] = "continuous"
    target_id: TargetId
    round_id: RoundId
    block: Block
    value: FiniteFloat


class BinaryResolution(Model):
    kind: Literal["binary"] = "binary"
    target_id: TargetId
    round_id: RoundId
    block: Block
    outcome: bool


type Resolution = Annotated[ContinuousResolution | BinaryResolution, Field(discriminator="kind")]


class ForecastMismatch(ValueError):
    """A forecast that is valid on its own but does not answer the target it names."""


def check_forecast(
    forecast: QuantileForecast | ProbabilityForecast, target: ContinuousTarget | BinaryTarget
) -> None:
    if forecast.target_id != target.id:
        raise ForecastMismatch(f"forecast is for {forecast.target_id!r}, not {target.id!r}")
    if forecast.kind != target.kind:
        raise ForecastMismatch(f"{target.id!r} is {target.kind}, the forecast is {forecast.kind}")
    if isinstance(forecast, QuantileForecast) and isinstance(target, ContinuousTarget):
        expected = len(target.quantile_levels)
        if len(forecast.values) != expected:
            raise ForecastMismatch(
                f"{target.id!r} needs {expected} quantiles, the forecast has {len(forecast.values)}"
            )
