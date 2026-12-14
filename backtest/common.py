"""Shared pieces: horizons, the time split, scoring and a day-block bootstrap."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pandas as pd
from numpy.typing import NDArray

DATA = Path(__file__).resolve().parent / "data"
RESULTS = Path(__file__).resolve().parent / "results"
BLOCKS_PER_DAY = 7200
STEP = 1800  # snapshot cadence in blocks, 6 hours
HORIZONS = {"1d": BLOCKS_PER_DAY, "7d": 7 * BLOCKS_PER_DAY}
TEST_DAYS = 14
QUANTILES = (0.05, 0.1, 0.25, 0.5, 0.75, 0.9, 0.95)
SEED = 7

Floats = NDArray[np.float64]


@dataclass(frozen=True)
class Split:
    """Origins up to `train_end` train (their targets land before `test_start`); origins
    from `test_start` test. The gap of one horizon means no training target overlaps the
    test period."""

    train_end: int
    test_start: int
    last_origin: int

    @classmethod
    def for_horizon(cls, first_block: int, last_block: int, horizon: int) -> Split:
        test_start = last_block - TEST_DAYS * BLOCKS_PER_DAY
        del first_block
        return cls(train_end=test_start - horizon, test_start=test_start, last_origin=last_block - horizon)

    def train(self, origins: pd.Series) -> pd.Series:
        return origins <= self.train_end

    def test(self, origins: pd.Series) -> pd.Series:
        return (origins >= self.test_start) & (origins <= self.last_origin)


def mae(y: Floats, p: Floats) -> float:
    return float(np.mean(np.abs(y - p)))


def pinball_rows(y: Floats, q: Floats, levels: tuple[float, ...] = QUANTILES) -> Floats:
    """Per-row pinball loss averaged over quantile levels (a discrete CRPS approximation,
    up to a factor of two); `q` has one column per level."""
    diff = y[:, None] - q
    tau = np.asarray(levels)[None, :]
    return np.mean(np.maximum(tau * diff, (tau - 1) * diff), axis=1)


def pinball(y: Floats, q: Floats, levels: tuple[float, ...] = QUANTILES) -> float:
    return float(np.mean(pinball_rows(y, q, levels)))


def coverage(y: Floats, q: Floats, low: int = 0, high: int = -1) -> float:
    return float(np.mean((y >= q[:, low]) & (y <= q[:, high])))


def block_bootstrap_ratio(
    days: NDArray[np.int64],
    loss_model: Floats,
    loss_base: Floats,
    draws: int = 500,
) -> tuple[float, float]:
    """95% interval of sum(loss_model)/sum(loss_base), resampling whole test days so
    serial correlation inside a day does not shrink the interval."""
    rng = np.random.default_rng(SEED)
    unique = np.unique(days)
    index = {d: np.flatnonzero(days == d) for d in unique}
    model_by_day = np.array([loss_model[index[d]].sum() for d in unique])
    base_by_day = np.array([loss_base[index[d]].sum() for d in unique])
    ratios = []
    for _ in range(draws):
        pick = rng.integers(0, len(unique), len(unique))
        ratios.append(model_by_day[pick].sum() / max(base_by_day[pick].sum(), 1e-12))
    low, high = np.percentile(ratios, [2.5, 97.5])
    return float(low), float(high)


def empirical_band(train_errors: Floats, center: Floats) -> Floats:
    """Quantile forecast = point forecast + empirical quantiles of training errors."""
    offsets = np.quantile(train_errors, QUANTILES)
    return center[:, None] + offsets[None, :]


def sorted_quantiles(q: Floats) -> Floats:
    """Independent quantile models can cross; sorting restores a valid distribution."""
    return np.sort(q, axis=1)


def write_table(name: str, frame: pd.DataFrame) -> None:
    RESULTS.mkdir(exist_ok=True)
    frame.to_csv(RESULTS / f"{name}.csv", index=False)
    (RESULTS / f"{name}.md").write_text(frame.to_markdown(index=False, floatfmt=".4g") + "\n")


Fitter = Callable[[pd.DataFrame, Floats], Callable[[pd.DataFrame], Floats]]
