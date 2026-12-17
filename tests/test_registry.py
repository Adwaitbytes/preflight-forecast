from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import pytest

from forecast.codec import SlotKind
from forecast.registry import RegistryError, load_registry, parse_registry

ROOT = Path(__file__).resolve().parent.parent


def minimal(**overrides: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "version": 1,
        "name": "t",
        "genesis_block": 0,
        "delta_blocks": 1800,
        "quantile_levels": [0.05, 0.25, 0.5, 0.75, 0.95],
        "families": [
            {"id": "a", "family": "burn_avg", "weight": 3, "horizon_s": 86400},
            {"id": "b", "family": "prune", "weight": 1, "horizon_s": 259200, "transform": "identity"},
        ],
    }
    data.update(overrides)
    return data


@pytest.mark.parametrize("name", ["testnet.json", "v1.json", "testnet_demo.json", "testnet_v2.json"])
def test_shipped_registries_load(name: str) -> None:
    loaded = load_registry(ROOT / "registry" / name)
    assert loaded.sha256 == hashlib.sha256((ROOT / "registry" / name).read_bytes()).digest()
    assert abs(sum(loaded.registry.omega(f.id) for f in loaded.registry.enabled) - 1.0) < 1e-12


def test_hash_is_over_the_exact_bytes() -> None:
    a = parse_registry(json.dumps(minimal()).encode())
    b = parse_registry(json.dumps(minimal(), indent=2).encode())
    assert a.registry == b.registry
    assert a.sha256 != b.sha256


def test_omega_renormalises_over_enabled_families() -> None:
    reg = parse_registry(json.dumps(minimal()).encode()).registry
    assert reg.omega("a") == 0.75 and reg.omega("b") == 0.25
    data = minimal()
    data["families"][1]["enabled"] = False
    reg = parse_registry(json.dumps(data).encode()).registry
    assert reg.omega("a") == 1.0
    with pytest.raises(RegistryError):
        reg.omega("b")


def test_family_kinds_and_daily_flag() -> None:
    reg = parse_registry(json.dumps(minimal()).encode()).registry
    a, b = reg.families
    assert a.kind is SlotKind.QUANTILE and a.is_daily
    assert b.kind is SlotKind.PROB and not b.is_daily
    assert reg.k == 5 and reg.horizon_blocks(b) == 21_600


@pytest.mark.parametrize(
    "bad",
    [
        minimal(quantile_levels=[0.5, 0.25]),
        minimal(families=[]),
        minimal(delta_blocks=0),
        minimal(families=[{"id": "a", "family": "burn_avg", "weight": 1, "horizon_s": 1}] * 2),
        minimal(families=[{"id": "a", "family": "nope", "weight": 1, "horizon_s": 1}]),
        minimal(families=[{"id": "a", "family": "burn_avg", "weight": 1, "horizon_s": 1, "enabled": False}]),
        minimal(surprise=1),
    ],
)
def test_rejects_invalid_registries(bad: dict[str, Any]) -> None:
    with pytest.raises(RegistryError):
        parse_registry(json.dumps(bad).encode())


def test_missing_file_is_a_registry_error(tmp_path: Path) -> None:
    with pytest.raises(RegistryError):
        load_registry(tmp_path / "absent.json")


@pytest.mark.parametrize("name", ["testnet.json", "v1.json", "testnet_demo.json", "testnet_v2.json"])
def test_shipped_registries_fit_one_sealed_field(name: str) -> None:
    """Admission rule A5: the whole registry fits the 960-byte timelock field."""
    from forecast import codec
    from forecast.sealing import MAX_TIMELOCK_BYTES

    registry = load_registry(ROOT / "registry" / name).registry
    layout = [
        spec.kind
        for spec in registry.enabled
        for _ in range(spec.subnets * (spec.per_subnet if spec.family == "prune" else 1))
    ]
    assert codec.payload_bytes(layout, registry.k) + 244 <= MAX_TIMELOCK_BYTES


def test_shipped_registries_follow_the_backtest() -> None:
    registry = load_registry(ROOT / "registry" / "testnet.json").registry
    weights = {spec.id: registry.omega(spec.id) for spec in registry.enabled}
    assert max(weights, key=weights.__getitem__) == "prune_7d"
    assert set(weights) == {"prune_7d", "prune_1d", "burn_avg_1d"}
    assert registry.beta == 15.0
    assert registry.window_rounds * registry.delta_blocks == 7 * 7_200  # a 7-day window


def test_testnet_v2_draws_daily_prunes_where_seats_change_hands() -> None:
    """The live 12-hour demo drew no prune in its first 240 instances; v2 asks a day ahead
    on the subnets with registrations (backtest/testnet_v2.py validated it offline)."""
    registry = load_registry(ROOT / "registry" / "testnet_v2.json").registry
    (spec,) = registry.enabled
    assert (spec.family, spec.horizon_s, spec.select) == ("prune", 86_400, "churn")
    assert (spec.subnets, spec.per_subnet, spec.candidates, spec.churn_days) == (10, 8, 20, 1.0)
    assert registry.delta_blocks == 300 and registry.history_days == 1.0
