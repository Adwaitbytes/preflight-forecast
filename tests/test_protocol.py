from __future__ import annotations

from typing import Any

import pytest
from pydantic import TypeAdapter, ValidationError

from forecast.protocol import (
    BinaryResolution,
    BinaryTarget,
    Commitment,
    ContinuousResolution,
    ContinuousTarget,
    ForecastMismatch,
    ForecastPayload,
    ProbabilityForecast,
    QuantileForecast,
    Resolution,
    Round,
    RoundPhase,
    Target,
    check_forecast,
)

from .keys import HOTKEY_A

LEVELS = (0.1, 0.5, 0.9)


def burn_target(**overrides: Any) -> ContinuousTarget:
    fields: dict[str, Any] = {
        "id": "burn.sn64",
        "netuid": 64,
        "horizon_blocks": 7200,
        "quantile_levels": LEVELS,
    }
    return ContinuousTarget(**(fields | overrides))


def test_continuous_target_round_trips_through_the_union() -> None:
    target = burn_target()
    parsed = TypeAdapter[Target](Target).validate_json(target.model_dump_json())
    assert parsed == target
    assert isinstance(parsed, ContinuousTarget)


def test_binary_target_is_chosen_by_kind() -> None:
    raw = '{"kind": "binary", "id": "pruned.sn64.uid2", "netuid": 64, "horizon_blocks": 50400}'
    assert isinstance(TypeAdapter[Target](Target).validate_json(raw), BinaryTarget)


@pytest.mark.parametrize(
    "levels",
    [(), (0.5, 0.5), (0.9, 0.1), (0.0, 0.5), (0.5, 1.0), (-0.1,), (float("nan"),)],
)
def test_target_rejects_bad_quantile_levels(levels: tuple[float, ...]) -> None:
    with pytest.raises(ValidationError):
        burn_target(quantile_levels=levels)


@pytest.mark.parametrize(
    "overrides",
    [{"horizon_blocks": 0}, {"netuid": -1}, {"netuid": 70_000}, {"id": "Has Spaces"}, {"id": ""}],
)
def test_target_rejects_bad_fields(overrides: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        burn_target(**overrides)


def test_binary_target_cannot_carry_quantile_levels() -> None:
    with pytest.raises(ValidationError):
        BinaryTarget.model_validate(
            {"id": "pruned", "netuid": 1, "horizon_blocks": 10, "quantile_levels": [0.5]}
        )


def test_models_are_frozen() -> None:
    target = burn_target()
    with pytest.raises(ValidationError):
        target.netuid = 3  # pyright: ignore[reportAttributeAccessIssue]  # the point of the test


def test_strict_mode_refuses_coercion() -> None:
    with pytest.raises(ValidationError):
        ContinuousTarget.model_validate(
            {"id": "burn", "netuid": "64", "horizon_blocks": 10, "quantile_levels": [0.5]}
        )


@pytest.mark.parametrize(
    ("open_block", "cutoff", "resolve"), [(10, 10, 20), (10, 20, 20), (30, 20, 40), (-1, 5, 9)]
)
def test_round_rejects_misordered_blocks(open_block: int, cutoff: int, resolve: int) -> None:
    with pytest.raises(ValidationError):
        Round(id=1, open_block=open_block, cutoff_block=cutoff, resolve_block=resolve)


@pytest.mark.parametrize(
    ("block", "phase"),
    [
        (99, RoundPhase.PENDING),
        (100, RoundPhase.OPEN),
        (199, RoundPhase.OPEN),
        (200, RoundPhase.REVEAL),
        (299, RoundPhase.REVEAL),
        (300, RoundPhase.RESOLVABLE),
        (10_000, RoundPhase.RESOLVABLE),
    ],
)
def test_round_phase_boundaries(block: int, phase: RoundPhase) -> None:
    round_ = Round(id=7, open_block=100, cutoff_block=200, resolve_block=300)
    assert round_.phase(block) is phase


def test_quantile_forecast_allows_ties_but_not_crossing() -> None:
    QuantileForecast(target_id="burn", values=(1.0, 1.0, 2.0))
    with pytest.raises(ValidationError):
        QuantileForecast(target_id="burn", values=(1.0, 3.0, 2.0))


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), float("-inf")])
def test_quantile_forecast_rejects_non_finite(bad: float) -> None:
    with pytest.raises(ValidationError):
        QuantileForecast(target_id="burn", values=(0.0, bad))


@pytest.mark.parametrize("p", [-0.01, 1.01, float("nan")])
def test_probability_forecast_bounds(p: float) -> None:
    with pytest.raises(ValidationError):
        ProbabilityForecast(target_id="pruned", probability=p)


def test_payload_rejects_two_forecasts_for_one_target() -> None:
    with pytest.raises(ValidationError):
        ForecastPayload(
            forecasts=(
                ProbabilityForecast(target_id="pruned", probability=0.2),
                ProbabilityForecast(target_id="pruned", probability=0.3),
            )
        )


def test_payload_rejects_empty() -> None:
    with pytest.raises(ValidationError):
        ForecastPayload(forecasts=())


def test_payload_parses_mixed_forecasts_from_json() -> None:
    payload = ForecastPayload(
        forecasts=(
            QuantileForecast(target_id="burn", values=(1.0, 2.0, 3.0)),
            ProbabilityForecast(target_id="pruned", probability=0.25),
        )
    )
    parsed = ForecastPayload.model_validate_json(payload.model_dump_json())
    assert parsed == payload
    assert parsed.for_target("pruned") == ProbabilityForecast(target_id="pruned", probability=0.25)
    assert parsed.for_target("missing") is None


def test_commitment_needs_a_lowercase_sha256_and_an_ss58_hotkey() -> None:
    Commitment(hotkey=HOTKEY_A, round_id=1, digest="ab" * 32, block=5)
    with pytest.raises(ValidationError):
        Commitment(hotkey=HOTKEY_A, round_id=1, digest="AB" * 32, block=5)
    with pytest.raises(ValidationError):
        Commitment(hotkey=HOTKEY_A, round_id=1, digest="ab" * 31, block=5)
    with pytest.raises(ValidationError):
        Commitment(hotkey="0xdeadbeef", round_id=1, digest="ab" * 32, block=5)


def test_resolution_union() -> None:
    adapter = TypeAdapter[Resolution](Resolution)
    continuous = ContinuousResolution(target_id="burn", round_id=1, block=9, value=500_000.0)
    binary = BinaryResolution(target_id="pruned", round_id=1, block=9, outcome=True)
    assert adapter.validate_json(continuous.model_dump_json()) == continuous
    assert adapter.validate_json(binary.model_dump_json()) == binary
    with pytest.raises(ValidationError):
        ContinuousResolution(target_id="burn", round_id=1, block=9, value=float("inf"))


def test_check_forecast_accepts_a_matching_forecast() -> None:
    check_forecast(QuantileForecast(target_id="burn.sn64", values=(1.0, 2.0, 3.0)), burn_target())
    pruned = BinaryTarget(id="pruned", netuid=64, horizon_blocks=10)
    check_forecast(ProbabilityForecast(target_id="pruned", probability=0.5), pruned)


@pytest.mark.parametrize(
    "forecast",
    [
        QuantileForecast(target_id="other", values=(1.0, 2.0, 3.0)),
        QuantileForecast(target_id="burn.sn64", values=(1.0, 2.0)),
        ProbabilityForecast(target_id="burn.sn64", probability=0.5),
    ],
)
def test_check_forecast_rejects_mismatches(forecast: QuantileForecast | ProbabilityForecast) -> None:
    with pytest.raises(ForecastMismatch):
        check_forecast(forecast, burn_target())
