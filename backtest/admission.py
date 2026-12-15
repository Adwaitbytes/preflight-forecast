"""Cost-based admission of prune instances on the mainnet panel (MECHANISM.md 5.9).

Every daily origin draws the instance set the subnet draws: on the 10 full subnets with
the most pool TAO, the 8 UIDs a registration would replace first. Each instance is
admitted only if forcing it costs at least KAPPA times what forcing it could earn:

    cost  = burn * sum_{i=0..k} 1.26^i          (k + 1 registrations reach prune rank k)
    gain  = repeats * W * E_round * (BETA / 4) * omega * (1 - q^2) / (n * Lbar_b)

with q the trailing prune rate of rank k (the B1 baseline), n = W * 80 instances in a
window, and the production registry's W, BETA, KAPPA and omega. E_round is the host
subnet's miner emission per (daily) round, swept from 0 to the panel median.

Reported per horizon and E_round: the share of instances and of subnets admitted, and on
the admitted test instances the gradient-boosting model's Brier skill against B1 (with a
95% day-block bootstrap interval) and AUC. Same model, features and split as
uid_models.py. Run from the environment that ran the backtest:

    ../preflight/.venv/bin/python backtest/admission.py
"""

from __future__ import annotations

import numpy as np
import pandas as pd
from common import BLOCKS_PER_DAY, DATA, HORIZONS, SEED, Split, block_bootstrap_ratio, write_table
from sklearn.ensemble import HistGradientBoostingClassifier
from sklearn.metrics import roc_auc_score
from uid_models import PRUNE_FEATURES, daily_panel, features, with_targets

UNIVERSE = 10
PER_SUBNET = 8
W, BETA, KAPPA = 7, 15.0, 3.0
OMEGA = {"1d": 0.3, "7d": 0.6}
REPEATS = {"1d": 1, "7d": 7}
BASE_BRIER = {"1d": 0.0334, "7d": 0.1313}
BURN_INCREASE = 1.26
# Host miner emission per daily round (TAO): testnet, small hosts, and the panel's p10
# and median subnet (scripts/manipulation_cost.py).
E_LEVELS = (0.0, 0.0001, 0.001, 0.01, 0.1, 1.0, 5.37, 11.26)


def instance_set(data: pd.DataFrame) -> pd.DataFrame:
    """Rows that are instances: prunable, rank < 8, on the top-10 full subnets by pool TAO."""
    tao = pd.read_parquet(DATA / "subnet_panel.parquet", columns=["block", "netuid", "tao_in"])
    data = data.merge(tao, on=["block", "netuid"], how="left")
    full = data[(data["num_uids"] >= data["max_uids"]) & (data["netuid"] != 0)]
    ranking = (full.groupby(["block", "netuid"])["tao_in"].first().reset_index()
               .sort_values(["block", "tao_in", "netuid"], ascending=[True, False, True]))
    ranking["pool_rank"] = ranking.groupby("block").cumcount()
    top = ranking[ranking["pool_rank"] < UNIVERSE][["block", "netuid"]]
    data = data.merge(top, on=["block", "netuid"], how="inner")
    return data[(data["immune"] == 0) & (data["owner"] == 0) & (data["rank_from_bottom"] < PER_SUBNET)].copy()


def main() -> None:
    df = features(daily_panel())
    first, last = int(df["block"].min()), int(df["block"].max())
    rows: list[dict[str, object]] = []
    for hname, horizon in HORIZONS.items():
        data = with_targets(df, horizon)
        split = Split.for_horizon(first, last, horizon)
        train_all = data[split.train(data["block"])]
        gbm = HistGradientBoostingClassifier(
            max_iter=300, learning_rate=0.05, max_leaf_nodes=31, min_samples_leaf=200, random_state=SEED,
        ).fit(train_all[PRUNE_FEATURES].fillna(0.0), train_all["replaced"].to_numpy())

        inst = instance_set(data)
        train, test = inst[split.train(inst["block"])], inst[split.test(inst["block"])].copy()
        rate = train.groupby("rank_from_bottom")["replaced"].agg(["sum", "count"])
        b1 = ((rate["sum"] + 1) / (rate["count"] + 2)).clip(0.01, 0.99)  # climatological_rate
        test["b1"] = test["rank_from_bottom"].map(b1).fillna(0.5)
        test["p"] = np.clip(gbm.predict_proba(test[PRUNE_FEATURES].fillna(0.0))[:, 1], 1e-6, 1 - 1e-6)
        rank = test["rank_from_bottom"].to_numpy()
        test["cost"] = test["burn_tao"].to_numpy() * np.array(
            [sum(BURN_INCREASE**i for i in range(int(k) + 1)) for k in rank]
        )
        n = W * UNIVERSE * PER_SUBNET
        per_tao = REPEATS[hname] * W * (BETA / 4) * OMEGA[hname] * (1 - test["b1"] ** 2) / (n * BASE_BRIER[hname])
        subnets_all = test.groupby("block")["netuid"].nunique().sum()
        for e_round in E_LEVELS:
            admitted = test[test["cost"] >= KAPPA * per_tao * e_round]
            row: dict[str, object] = {
                "horizon": hname, "e_round_tao": e_round, "instances": len(test),
                "admitted_share": len(admitted) / len(test),
                "subnet_share": admitted.groupby("block")["netuid"].nunique().sum() / subnets_all,
                "admitted_positive_rate": float(admitted["replaced"].mean()) if len(admitted) else np.nan,
            }
            y = admitted["replaced"].to_numpy()
            if len(admitted) and 0 < y.sum() < len(y):
                loss = (admitted["p"].to_numpy() - y) ** 2
                base = (admitted["b1"].to_numpy() - y) ** 2
                days = (admitted["block"].to_numpy() // BLOCKS_PER_DAY).astype(np.int64)
                low, high = block_bootstrap_ratio(days, loss, base)
                row.update(
                    brier_skill_vs_b1=1 - loss.sum() / base.sum(), bss_ci_low=1 - high, bss_ci_high=1 - low,
                    auc=roc_auc_score(y, admitted["p"].to_numpy()),
                )
            rows.append(row)
            print(f"{hname} E={e_round}: admitted {row['admitted_share']:.3f} of {len(test)}", flush=True)
    write_table("admission", pd.DataFrame(rows))


if __name__ == "__main__":
    main()
