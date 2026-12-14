"""Backtest subnet-level continuous targets at 1 and 7 day horizons.

Each target is modelled in log space, z = log(x + eps), as the change z(t+h) - z(t), so
persistence is a zero forecast and MAE in log space reads as typical relative error.
Raw-unit MAE is reported too. Every feature uses only snapshots at or before the origin.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd
from common import (
    BLOCKS_PER_DAY,
    DATA,
    HORIZONS,
    QUANTILES,
    SEED,
    STEP,
    Floats,
    Split,
    block_bootstrap_ratio,
    coverage,
    empirical_band,
    mae,
    pinball_rows,
    sorted_quantiles,
    write_table,
)
from sklearn.ensemble import HistGradientBoostingRegressor
from sklearn.linear_model import Ridge
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler


@dataclass(frozen=True)
class Target:
    column: str
    eps: float
    label: str


TARGETS = (
    Target("seat_pay_tao_day", 1e-4, "Pay per seat (TAO/day, non-owner seat)"),
    Target("owner_share", 1e-3, "Owner/burn share of miner incentive"),
    Target("burn_tao", 1e-6, "Registration cost Burn (TAO)"),
    Target("emission_share", 1e-6, "Subnet emission share"),
    Target("spot_price", 1e-9, "Alpha spot price (TAO)"),
    Target("moving_price", 1e-9, "Alpha moving price (TAO)"),
)

LAGS = {"6h": 1, "1d": 4, "3d": 12, "7d": 28}


def _registrations(uid: pd.DataFrame) -> pd.DataFrame:
    """Registrations per subnet in the last 1 and 7 days, from BlockAtRegistration at t."""
    age = uid["block"] - uid["block_at_registration"]
    frame = uid[["block", "netuid"]].assign(
        regs_1d=(age >= 0) & (age < BLOCKS_PER_DAY),
        regs_7d=(age >= 0) & (age < 7 * BLOCKS_PER_DAY),
    )
    return frame.groupby(["block", "netuid"])[["regs_1d", "regs_7d"]].sum().reset_index()


def features(panel: pd.DataFrame, target: Target) -> pd.DataFrame:
    df = panel.sort_values(["netuid", "block"]).copy()
    df["z"] = np.log(df[target.column].clip(lower=0) + target.eps)
    g = df.groupby("netuid")["z"]
    for name, k in LAGS.items():
        df[f"d_{name}"] = df["z"] - g.shift(k)
    df["dev_mean_1d"] = df["z"] - g.transform(lambda s: s.rolling(4, min_periods=2).mean())
    df["dev_mean_7d"] = df["z"] - g.transform(lambda s: s.rolling(28, min_periods=10).mean())
    step = g.diff()
    df["vol_7d"] = step.groupby(df["netuid"]).transform(lambda s: s.rolling(28, min_periods=10).std())
    df["flat_7d"] = (step.abs() < 1e-12).astype(float).groupby(df["netuid"]).transform(
        lambda s: s.rolling(28, min_periods=10).mean()
    )
    df["market_d_1d"] = df.groupby("block")["d_1d"].transform("mean")
    df["log_burn"] = np.log(df["burn_tao"] + 1e-6)
    df["burn_over_min"] = np.log((df["burn"] + 1) / (df["min_burn"] + 1))
    df["burn_under_max"] = np.log((df["max_burn"] + 1) / (df["burn"] + 1))
    df["log_price"] = np.log(df["spot_price"] + 1e-9)
    pg = df.groupby("netuid")["log_price"]
    df["price_d_1d"] = df["log_price"] - pg.shift(4)
    df["price_d_7d"] = df["log_price"] - pg.shift(28)
    df["price_vs_moving"] = df["log_price"] - np.log(df["moving_price"] + 1e-9)
    df["fill"] = df["num_uids"] / df["max_uids"].clip(lower=1)
    df["paid_frac"] = df["paid_uids"] / df["occupied"].clip(lower=1)
    df["regs_1d_frac"] = df["regs_1d"] / df["max_uids"].clip(lower=1)
    df["regs_7d_frac"] = df["regs_7d"] / df["max_uids"].clip(lower=1)
    df["immunity_days"] = df["immunity_period"] / BLOCKS_PER_DAY
    df["subnet_age_days"] = (df["block"] - df["network_registered_at"]) / BLOCKS_PER_DAY
    return df


FEATURES = [
    "z", "d_6h", "d_1d", "d_3d", "d_7d", "dev_mean_1d", "dev_mean_7d", "vol_7d", "flat_7d",
    "market_d_1d", "log_burn", "burn_over_min", "burn_under_max", "log_price", "price_d_1d",
    "price_d_7d", "price_vs_moving", "emission_share", "owner_share", "fill", "paid_frac",
    "regs_1d_frac", "regs_7d_frac", "registration_allowed", "immunity_days", "subnet_age_days",
    "top_share",
]


def with_target(df: pd.DataFrame, horizon: int) -> pd.DataFrame:
    steps = horizon // STEP
    future = df.groupby("netuid")["z"].shift(-steps)
    future_block = df.groupby("netuid")["block"].shift(-steps)
    out = df.assign(dz=future - df["z"], future_block=future_block)
    return out[(out["future_block"] == out["block"] + horizon) & out["dz"].notna()]


def evaluate(panel: pd.DataFrame, uid: pd.DataFrame) -> pd.DataFrame:
    panel = panel.merge(_registrations(uid), on=["block", "netuid"], how="left").fillna(
        {"regs_1d": 0, "regs_7d": 0}
    )
    rows: list[dict[str, object]] = []
    first, last = int(panel["block"].min()), int(panel["block"].max())
    for target in TARGETS:
        base = features(panel, target)
        for hname, horizon in HORIZONS.items():
            df = with_target(base, horizon).dropna(subset=["d_7d", "vol_7d", "dev_mean_7d"])
            split = Split.for_horizon(first, last, horizon)
            train, test = df[split.train(df["block"])], df[split.test(df["block"])]
            y_tr, y_te = train["dz"].to_numpy(), test["dz"].to_numpy()
            x_tr, x_te = train[FEATURES].fillna(0.0), test[FEATURES].fillna(0.0)
            z_te = test["z"].to_numpy()
            raw_te = np.exp(z_te + y_te) - target.eps
            days = (test["block"].to_numpy() // BLOCKS_PER_DAY).astype(np.int64)

            ridge = make_pipeline(StandardScaler(), Ridge(alpha=10.0)).fit(x_tr, y_tr)
            gbm = HistGradientBoostingRegressor(
                loss="absolute_error", max_iter=300, learning_rate=0.05, max_leaf_nodes=15,
                min_samples_leaf=50, l2_regularization=1.0, random_state=SEED,
            ).fit(x_tr, y_tr)
            points: dict[str, Floats] = {
                "persistence": np.zeros(len(test)),
                "mean_1d": -test["dev_mean_1d"].to_numpy(),
                "mean_7d": -test["dev_mean_7d"].to_numpy(),
                "trend_7d": test["d_7d"].to_numpy() * horizon / (7 * BLOCKS_PER_DAY),
                "ridge": ridge.predict(x_te),
                "gbm": gbm.predict(x_te),
            }
            base_loss = np.abs(y_te)
            unchanged = float(np.mean(np.abs(y_te) < 1e-9))

            q_persist = empirical_band(y_tr, np.zeros(len(test)))
            # A tougher baseline: each subnet's own training error quantiles (pooled when a
            # subnet has fewer than 20 training rows).
            own = train.groupby("netuid")["dz"].agg(lambda s: np.quantile(s, QUANTILES) if len(s) >= 20 else None)
            pooled = np.quantile(y_tr, QUANTILES)
            q_persist_own = np.vstack([
                own.get(n) if own.get(n) is not None else pooled for n in test["netuid"].to_numpy()
            ])
            q_gbm = sorted_quantiles(np.column_stack([
                HistGradientBoostingRegressor(
                    loss="quantile", quantile=tau, max_iter=200, learning_rate=0.05,
                    max_leaf_nodes=15, min_samples_leaf=50, random_state=SEED,
                ).fit(x_tr, y_tr).predict(x_te)
                for tau in QUANTILES
            ]))
            pin_rows_persist = pinball_rows(y_te, q_persist)
            pin_rows_gbm = pinball_rows(y_te, q_gbm)
            pin_persist, pin_gbm = float(pin_rows_persist.mean()), float(pin_rows_gbm.mean())
            pin_low, pin_high = block_bootstrap_ratio(days, pin_rows_gbm, pin_rows_persist)
            pin_rows_own = pinball_rows(y_te, q_persist_own)
            own_low, own_high = block_bootstrap_ratio(days, pin_rows_gbm, pin_rows_own)

            for model, pred in points.items():
                loss = np.abs(y_te - pred)
                low, high = block_bootstrap_ratio(days, loss, base_loss)
                raw_pred = np.exp(z_te + pred) - target.eps
                rows.append({
                    "target": target.column, "horizon": hname, "model": model,
                    "n_train": len(train), "n_test": len(test), "subnets": test["netuid"].nunique(),
                    "unchanged_frac": unchanged,
                    "mae_log": mae(y_te, pred),
                    "skill_vs_persist": 1 - loss.sum() / max(base_loss.sum(), 1e-12),
                    "skill_ci_low": 1 - high, "skill_ci_high": 1 - low,
                    "mae_raw": mae(raw_te, raw_pred),
                    "median_abs_log_err": float(np.median(loss)),
                    "pinball_log": pin_gbm if model == "gbm" else (pin_persist if model == "persistence" else np.nan),
                    "pinball_skill": (1 - pin_gbm / pin_persist) if model == "gbm" else np.nan,
                    "pinball_skill_ci": f"{1 - pin_high:.3f}..{1 - pin_low:.3f}" if model == "gbm" else "",
                    "pinball_skill_vs_own_band": (1 - pin_gbm / float(pin_rows_own.mean())) if model == "gbm" else np.nan,
                    "own_band_ci": f"{1 - own_high:.3f}..{1 - own_low:.3f}" if model == "gbm" else "",
                    "cov90": coverage(y_te, q_gbm) if model == "gbm" else (coverage(y_te, q_persist) if model == "persistence" else np.nan),
                })
            print(f"{target.column:18s} {hname}: persist {mae(y_te, points['persistence']):.4f} "
                  f"gbm {mae(y_te, points['gbm']):.4f} ridge {mae(y_te, points['ridge']):.4f} "
                  f"pinball {pin_persist:.4f}->{pin_gbm:.4f} unchanged {unchanged:.2f}", flush=True)
    return pd.DataFrame(rows)


def main() -> None:
    panel = pd.read_parquet(DATA / "subnet_panel.parquet")
    uid = pd.read_parquet(DATA / "uid_panel.parquet", columns=["block", "netuid", "block_at_registration"])
    write_table("continuous", evaluate(panel, uid))


if __name__ == "__main__":
    main()
