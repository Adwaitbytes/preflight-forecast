"""Day-to-day noise in prune-risk skill, used to size the softmax temperature BETA.

A validator would score each miner by Brier skill against the base rate over a scoring
window. BETA must separate real gaps between forecasters (rule < logistic < gbm) while
keeping day-to-day noise from reshuffling weights. This refits the 1-day prune models
and reports per-day Brier skill and the per-day gap between models.
"""

from __future__ import annotations

import numpy as np
import pandas as pd
from common import BLOCKS_PER_DAY, HORIZONS, SEED, Split, write_table
from sklearn.ensemble import HistGradientBoostingClassifier
from sklearn.linear_model import LogisticRegression
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler
from uid_models import PRUNE_FEATURES, _sample, daily_panel, features, with_targets


def main() -> None:
    df = features(daily_panel())
    first, last = int(df["block"].min()), int(df["block"].max())
    horizon = HORIZONS["1d"]
    data = with_targets(df, horizon)
    data["rule_score"] = np.where(
        (data["immune"] == 0) & (data["owner"] == 0),
        (data["regs_7d"] / 7) / (data["rank_from_bottom"] + 1),
        0.0,
    )
    split = Split.for_horizon(first, last, horizon)
    train = _sample(data[split.train(data["block"])], 1_500_000)
    test = data[split.test(data["block"])].copy()
    y_tr = train["replaced"].to_numpy()
    x_tr, x_te = train[PRUNE_FEATURES].fillna(0.0), test[PRUNE_FEATURES].fillna(0.0)
    test["p_base"] = y_tr.mean()
    test["p_rule"] = LogisticRegression().fit(np.log1p(train[["rule_score"]]), y_tr).predict_proba(
        np.log1p(test[["rule_score"]]))[:, 1]
    test["p_logistic"] = make_pipeline(StandardScaler(), LogisticRegression(max_iter=2000)).fit(
        x_tr, y_tr).predict_proba(x_te)[:, 1]
    test["p_gbm"] = HistGradientBoostingClassifier(
        max_iter=300, learning_rate=0.05, max_leaf_nodes=31, min_samples_leaf=200, random_state=SEED,
    ).fit(x_tr, y_tr).predict_proba(x_te)[:, 1]

    rows = []
    for block, day in test.groupby("block"):
        y = day["replaced"].to_numpy()
        base = np.sum((day["p_base"].to_numpy() - y) ** 2)
        row: dict[str, float] = {"day": (block - first) / BLOCKS_PER_DAY, "positives": float(y.sum())}
        for model in ("rule", "logistic", "gbm"):
            row[f"bss_{model}"] = 1 - np.sum((day[f"p_{model}"].to_numpy() - y) ** 2) / base
        rows.append(row)
    daily = pd.DataFrame(rows)
    daily["gap_gbm_logistic"] = daily["bss_gbm"] - daily["bss_logistic"]
    daily["gap_logistic_rule"] = daily["bss_logistic"] - daily["bss_rule"]
    write_table("prune_daily_skill", daily)
    summary = daily.drop(columns=["day"]).agg(["mean", "std", "min", "max"]).T.reset_index()
    write_table("prune_daily_skill_summary", summary)
    print(summary.to_string())


if __name__ == "__main__":
    main()
