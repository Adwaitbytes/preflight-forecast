"""Backtest per-UID targets on daily origins: incentive share and prune risk.

Prune label: the hotkey at (netuid, uid) is replaced within the horizon, i.e. its
BlockAtRegistration or hotkey differs at t + h. A re-registration always moves
BlockAtRegistration past t, so comparing the two endpoints misses nothing in between.

The rule baseline follows the chain's pruning order (`get_neuron_to_prune`): a new
registration evicts the non-immune, non-owner UID with the lowest emission. Its score is
the expected registrations over the horizon (last week's rate) over the UID's position
from the bottom, so UIDs nearest the cut with the most registration pressure rank first.
"""

from __future__ import annotations

import numpy as np
import pandas as pd
from common import (
    BLOCKS_PER_DAY,
    DATA,
    HORIZONS,
    QUANTILES,
    SEED,
    Floats,
    Split,
    block_bootstrap_ratio,
    coverage,
    empirical_band,
    mae,
    pinball,
    pinball_rows,
    sorted_quantiles,
    write_table,
)
from sklearn.ensemble import HistGradientBoostingClassifier, HistGradientBoostingRegressor
from sklearn.linear_model import LogisticRegression, Ridge
from sklearn.metrics import brier_score_loss, log_loss, roc_auc_score
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler

EPS = 1e-6


def daily_panel() -> pd.DataFrame:
    uid = pd.read_parquet(DATA / "uid_panel.parquet")
    last = int(uid["block"].max())
    uid = uid[(last - uid["block"]) % BLOCKS_PER_DAY == 0].copy()
    subnets = pd.read_parquet(
        DATA / "subnet_panel.parquet",
        columns=["block", "netuid", "immunity_period", "burn_tao", "max_uids", "num_uids",
                 "registration_allowed", "paid_uids", "occupied", "owner_share"],
    )
    return uid.merge(subnets, on=["block", "netuid"], how="inner").sort_values(["netuid", "uid", "block"])


def features(df: pd.DataFrame) -> pd.DataFrame:
    df = df.copy()
    g = df.groupby(["netuid", "uid"])
    df["inc_lag1"] = g["inc_share"].shift(1)
    df["inc_mean7"] = g["inc_share"].transform(lambda s: s.rolling(7, min_periods=1).mean())
    df["inc_max7"] = g["inc_share"].transform(lambda s: s.rolling(7, min_periods=1).max())
    df["same_hotkey_1d"] = (g["hotkey"].shift(1) == df["hotkey"]).astype(float)
    df["age_days"] = (df["block"] - df["block_at_registration"]) / BLOCKS_PER_DAY
    df["immune"] = (df["block"] - df["block_at_registration"] < df["immunity_period"]).astype(float)
    df["immunity_left_days"] = ((df["immunity_period"] - (df["block"] - df["block_at_registration"])).clip(lower=0)
                                / BLOCKS_PER_DAY)
    df["stale_days"] = ((df["block"] - df["last_update"]) / BLOCKS_PER_DAY).clip(lower=0, upper=365)
    df["log_stake"] = np.log1p(df["total_stake"].astype("float64") / 1e9)
    df["has_dividends"] = (df["dividends"] > 0).astype(float)
    df["owner"] = df["is_owner"].astype(float)
    df["vpermit"] = df["validator_permit"].astype(float)

    sub = df.groupby(["block", "netuid"])
    df["regs_1d"] = sub["age_days"].transform(lambda a: ((a >= 0) & (a < 1)).sum())
    df["regs_7d"] = sub["age_days"].transform(lambda a: ((a >= 0) & (a < 7)).sum())
    df["log_burn"] = np.log(df["burn_tao"] + 1e-6)
    df["fill"] = df["num_uids"] / df["max_uids"].clip(lower=1)
    df["paid_frac"] = df["paid_uids"] / df["occupied"].clip(lower=1)

    prunable = (df["immune"] == 0) & (df["owner"] == 0)
    key = df["emission"].astype("float64") + df["inc_share"] * 1e-3  # emission first, incentive breaks ties
    ranked = key.where(prunable).groupby([df["block"], df["netuid"]]).rank(method="first")
    df["rank_from_bottom"] = ranked.fillna(9999) - 1
    df["n_prunable"] = prunable.groupby([df["block"], df["netuid"]]).transform("sum")
    df["rank_pct"] = (df["rank_from_bottom"] / df["n_prunable"].clip(lower=1)).clip(upper=1.5)
    return df


INC_FEATURES = [
    "inc_share", "inc_lag1", "inc_mean7", "inc_max7", "same_hotkey_1d", "age_days", "immune",
    "immunity_left_days", "stale_days", "log_stake", "has_dividends", "owner", "vpermit",
    "regs_1d", "regs_7d", "log_burn", "fill", "paid_frac", "owner_share", "rank_pct",
]
PRUNE_FEATURES = INC_FEATURES + ["rank_from_bottom", "n_prunable"]


def with_targets(df: pd.DataFrame, horizon: int) -> pd.DataFrame:
    steps = horizon // BLOCKS_PER_DAY
    g = df.groupby(["netuid", "uid"])
    out = df.assign(
        future_block=g["block"].shift(-steps),
        future_bar=g["block_at_registration"].shift(-steps),
        future_hotkey=g["hotkey"].shift(-steps),
        future_inc=g["inc_share"].shift(-steps),
    )
    out = out[out["future_block"] == out["block"] + horizon].copy()
    out["replaced"] = ((out["future_bar"] != out["block_at_registration"])
                       | (out["future_hotkey"] != out["hotkey"])).astype(int)
    return out


def _sample(frame: pd.DataFrame, n: int) -> pd.DataFrame:
    return frame.sample(n=n, random_state=SEED) if len(frame) > n else frame


def incentive(df: pd.DataFrame, first: int, last: int) -> list[dict[str, object]]:
    rows: list[dict[str, object]] = []
    for hname, horizon in HORIZONS.items():
        data = with_targets(df, horizon)
        split = Split.for_horizon(first, last, horizon)
        train = _sample(data[split.train(data["block"])], 1_500_000)
        test = data[split.test(data["block"])]
        # Models learn the change from today's share, so a shrunk model falls back to persistence.
        x_tr = train[INC_FEATURES].fillna(0.0)
        y_tr = (train["future_inc"] - train["inc_share"]).to_numpy()
        ridge = make_pipeline(StandardScaler(), Ridge(alpha=10.0)).fit(x_tr, y_tr)
        gbm = HistGradientBoostingRegressor(
            loss="absolute_error", max_iter=300, learning_rate=0.05, max_leaf_nodes=31,
            min_samples_leaf=200, random_state=SEED,
        ).fit(x_tr, y_tr)
        paid_tr = train[train["inc_share"] > 0]
        q_models = [
            HistGradientBoostingRegressor(
                loss="quantile", quantile=tau, max_iter=200, learning_rate=0.05, max_leaf_nodes=31,
                min_samples_leaf=200, random_state=SEED,
            ).fit(paid_tr[INC_FEATURES].fillna(0.0), (paid_tr["future_inc"] - paid_tr["inc_share"]).to_numpy())
            for tau in QUANTILES
        ]
        persist_err_tr = (paid_tr["future_inc"] - paid_tr["inc_share"]).to_numpy()
        for subset, mask in (("all seats", np.ones(len(test), bool)), ("paid at t", test["inc_share"].to_numpy() > 0)):
            t = test[mask]
            x_te, y_te = t[INC_FEATURES].fillna(0.0), t["future_inc"].to_numpy()
            days = (t["block"].to_numpy() // BLOCKS_PER_DAY).astype(np.int64)
            preds: dict[str, Floats] = {
                "persistence": t["inc_share"].to_numpy(),
                "mean_7d": t["inc_mean7"].to_numpy(),
                "ridge": (t["inc_share"].to_numpy() + ridge.predict(x_te)).clip(0, 1),
                "gbm": (t["inc_share"].to_numpy() + gbm.predict(x_te)).clip(0, 1),
            }
            base_loss = np.abs(y_te - preds["persistence"])
            q_gbm = (t["inc_share"].to_numpy()[:, None]
                     + sorted_quantiles(np.column_stack([m.predict(x_te) for m in q_models]))).clip(0, 1)
            q_persist = empirical_band(persist_err_tr, preds["persistence"]).clip(0, 1)
            pin_g, pin_p = pinball_rows(y_te, q_gbm), pinball_rows(y_te, q_persist)
            pin_low, pin_high = block_bootstrap_ratio(days, pin_g, pin_p)
            for model, pred in preds.items():
                loss = np.abs(y_te - pred)
                low, high = block_bootstrap_ratio(days, loss, base_loss)
                probabilistic = subset == "paid at t" and model in ("persistence", "gbm")
                q = q_gbm if model == "gbm" else q_persist
                rows.append({
                    "target": "uid_incentive_share", "subset": subset, "horizon": hname, "model": model,
                    "n_train": len(train), "n_test": len(t), "unchanged_frac": float(np.mean(np.abs(y_te - t["inc_share"]) < 1e-9)),
                    "mae_bp": mae(y_te, pred) * 1e4,
                    "skill_vs_persist": 1 - loss.sum() / max(base_loss.sum(), 1e-12),
                    "skill_ci_low": 1 - high, "skill_ci_high": 1 - low,
                    "pinball_bp": pinball(y_te, q) * 1e4 if probabilistic else np.nan,
                    "pinball_skill": (1 - pin_g.sum() / pin_p.sum()) if probabilistic and model == "gbm" else np.nan,
                    "pinball_skill_ci": f"{1 - pin_high:.3f}..{1 - pin_low:.3f}" if probabilistic and model == "gbm" else "",
                    "cov90": coverage(y_te, q) if probabilistic else np.nan,
                })
            print(f"uid inc {hname} {subset}: persist {mae(y_te, preds['persistence']) * 1e4:.2f}bp "
                  f"gbm {mae(y_te, preds['gbm']) * 1e4:.2f}bp", flush=True)
    return rows


def prune(df: pd.DataFrame, first: int, last: int) -> list[dict[str, object]]:
    rows: list[dict[str, object]] = []
    for hname, horizon in HORIZONS.items():
        data = with_targets(df, horizon)
        data["rule_score"] = np.where(
            (data["immune"] == 0) & (data["owner"] == 0),
            (data["regs_7d"] * horizon / (7 * BLOCKS_PER_DAY)) / (data["rank_from_bottom"] + 1),
            0.0,
        )
        split = Split.for_horizon(first, last, horizon)
        train = _sample(data[split.train(data["block"])], 1_500_000)
        test = data[split.test(data["block"])]
        y_tr, y_te = train["replaced"].to_numpy(), test["replaced"].to_numpy()
        base_rate = float(y_tr.mean())

        rule = LogisticRegression().fit(np.log1p(train[["rule_score"]]), y_tr)
        logit = make_pipeline(StandardScaler(), LogisticRegression(max_iter=2000, C=1.0)).fit(
            train[PRUNE_FEATURES].fillna(0.0), y_tr
        )
        gbm = HistGradientBoostingClassifier(
            max_iter=300, learning_rate=0.05, max_leaf_nodes=31, min_samples_leaf=200, random_state=SEED,
        ).fit(train[PRUNE_FEATURES].fillna(0.0), y_tr)
        x_te = test[PRUNE_FEATURES].fillna(0.0)
        probs: dict[str, Floats] = {
            "base_rate": np.full(len(test), base_rate),
            "rule (lowest emission, non-immune)": rule.predict_proba(np.log1p(test[["rule_score"]]))[:, 1],
            "logistic": logit.predict_proba(x_te)[:, 1],
            "gbm": gbm.predict_proba(x_te)[:, 1],
        }
        days = (test["block"].to_numpy() // BLOCKS_PER_DAY).astype(np.int64)
        base_loss = (probs["base_rate"] - y_te) ** 2
        for model, p in probs.items():
            p = np.clip(p, EPS, 1 - EPS)
            loss = (p - y_te) ** 2
            low, high = block_bootstrap_ratio(days, loss, base_loss)
            top = np.argsort(-p)[: max(1, int(y_te.sum()))]
            rows.append({
                "target": "prune_replaced", "horizon": hname, "model": model,
                "n_train": len(train), "n_test": len(test), "test_positive_rate": float(y_te.mean()),
                "train_base_rate": base_rate,
                "brier": brier_score_loss(y_te, p), "brier_skill": 1 - loss.sum() / base_loss.sum(),
                "bss_ci_low": 1 - high, "bss_ci_high": 1 - low,
                "log_loss": log_loss(y_te, p, labels=[0, 1]),
                "auc": roc_auc_score(y_te, p) if model != "base_rate" else 0.5,
                "precision_at_k": float(y_te[top].mean()),
            })
        print(f"prune {hname}: rate {y_te.mean():.4f} " + " ".join(
            f"{r['model'][:8]} auc={r['auc']:.3f} bss={r['brier_skill']:.3f}" for r in rows[-4:]), flush=True)
    return rows


def main() -> None:
    df = features(daily_panel())
    first, last = int(df["block"].min()), int(df["block"].max())
    write_table("uid_incentive", pd.DataFrame(incentive(df, first, last)))
    write_table("prune", pd.DataFrame(prune(df, first, last)))


if __name__ == "__main__":
    main()
