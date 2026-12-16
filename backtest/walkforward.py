"""Walk-forward (rolling-origin) evaluation of prune risk.

The single split in `uid_models.py` holds out the last 14 days, which leaves the 7-day
horizon with one or two independent weeks. Here the test period is cut into consecutive,
non-overlapping 7-day windows of daily origins, ending at the last origin whose 7-day
outcome is known. Every model is refitted for each window on origins whose outcomes
resolved before the window opens (training origins end one horizon before it), so no
training label overlaps the window. Both horizons use the same windows.

Two families of models are scored per window:

- the panel models of `uid_models.py` (base rate, the chain-rule logistic, logistic
  regression and gradient boosting on every occupied UID of every subnet);
- the light logistic model the miners run (`forecast.prune_model` through the `trend`
  strategy), on the instances the subnet actually asks about: the testnet registry's
  10 full subnets with the most pool TAO, the 8 UIDs first in the pruning order on each.
  It is replayed from the cached snapshots with the miner's own code, refitted daily on
  its trailing 30 days exactly as a miner does. The panel's gradient boosting and the
  registry baseline B1 (the smoothed same-bucket rate validators score against) are
  scored on those same instances for comparison.

Writes `results/walkforward.{csv,md}` (one row per window, horizon and model) and
`results/walkforward_summary.{csv,md}` (mean, standard deviation, range and a t interval
of the mean across windows).

Run from the preflight-forecast checkout so the `forecast` package is importable:

    uv run python backtest/walkforward.py
"""

from __future__ import annotations

import math
import sys
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pandas as pd
from common import BLOCKS_PER_DAY, HORIZONS, SEED, Floats, write_table
from numpy.typing import NDArray
from scipy import stats
from sklearn.ensemble import HistGradientBoostingClassifier
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import roc_auc_score
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler
from uid_models import PRUNE_FEATURES, _sample, daily_panel, features, with_targets

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from forecast.codec import Prob  # noqa: E402
from forecast.registry import load_registry  # noqa: E402
from forecast.sim.fakes import BlockClock  # noqa: E402
from forecast.sim.worlds import ParquetSource  # noqa: E402
from forecast.strategies import Trend  # noqa: E402
from forecast.targets import Prune, build_family  # noqa: E402

EPS = 1e-6
WINDOW_DAYS = 7
MAX_WINDOWS = 8
MIN_TRAIN_DAYS = 14  # origins a window's 7-day models must have before it, else it is dropped
MAX_TRAIN_ROWS = 1_000_000
REGISTRY = ROOT / "registry" / "testnet.json"
RAW = Path(__file__).resolve().parent / "data" / "raw"


@dataclass(frozen=True)
class Window:
    index: int
    start: int  # first test origin
    end: int  # last test origin

    def label(self) -> str:
        return f"W{self.index}"


def windows(first: int, last_block: int) -> list[Window]:
    """Non-overlapping 7-day origin windows, newest last, ending at the last origin whose
    7-day outcome is known. A window needs MIN_TRAIN_DAYS of 7-day training origins."""
    week = WINDOW_DAYS * BLOCKS_PER_DAY
    end = last_block - HORIZONS["7d"]
    out: list[Window] = []
    while len(out) < MAX_WINDOWS:
        start = end - week + BLOCKS_PER_DAY
        if start - HORIZONS["7d"] - first < MIN_TRAIN_DAYS * BLOCKS_PER_DAY:
            break
        out.append(Window(0, start, end))
        end = start - BLOCKS_PER_DAY
    out.reverse()
    return [Window(i + 1, w.start, w.end) for i, w in enumerate(out)]


def _scores(y: NDArray[np.int64], p: Floats, base: Floats) -> dict[str, float]:
    p = np.clip(p, EPS, 1 - EPS)
    loss, base_loss = (p - y) ** 2, (base - y) ** 2
    both = 0 < y.sum() < len(y)
    return {
        "brier": float(loss.mean()),
        "brier_skill": float(1 - loss.sum() / max(base_loss.sum(), 1e-12)),
        "auc": float(roc_auc_score(y, p)) if both and np.ptp(p) > 0 else 0.5 if both else math.nan,
    }


def panel_models(df: pd.DataFrame, wins: list[Window]) -> tuple[list[dict[str, object]], pd.DataFrame]:
    """Score the panel models per window; also return gbm's test predictions keyed by
    (horizon, block, netuid, uid), to score them on the deployed instances."""
    rows: list[dict[str, object]] = []
    keep: list[pd.DataFrame] = []
    for hname, horizon in HORIZONS.items():
        data = with_targets(df, horizon)
        data["rule_score"] = np.where(
            (data["immune"] == 0) & (data["owner"] == 0),
            (data["regs_7d"] * horizon / (7 * BLOCKS_PER_DAY)) / (data["rank_from_bottom"] + 1),
            0.0,
        )
        for w in wins:
            train = _sample(data[data["block"] <= w.start - horizon], MAX_TRAIN_ROWS)
            test = data[(data["block"] >= w.start) & (data["block"] <= w.end)]
            y_tr, y_te = train["replaced"].to_numpy(), test["replaced"].to_numpy()
            base_rate = float(y_tr.mean())
            rule = LogisticRegression().fit(np.log1p(train[["rule_score"]]), y_tr)
            logit = make_pipeline(StandardScaler(), LogisticRegression(max_iter=2000)).fit(
                train[PRUNE_FEATURES].fillna(0.0), y_tr
            )
            gbm = HistGradientBoostingClassifier(
                max_iter=300, learning_rate=0.05, max_leaf_nodes=31, min_samples_leaf=200, random_state=SEED,
            ).fit(train[PRUNE_FEATURES].fillna(0.0), y_tr)
            x_te = test[PRUNE_FEATURES].fillna(0.0)
            base = np.full(len(test), base_rate)
            probs: dict[str, Floats] = {
                "base rate": base,
                "chain rule": rule.predict_proba(np.log1p(test[["rule_score"]]))[:, 1],
                "logistic": logit.predict_proba(x_te)[:, 1],
                "gbm": gbm.predict_proba(x_te)[:, 1],
            }
            for model, p in probs.items():
                rows.append({
                    "universe": "all UIDs", "horizon": hname, "window": w.label(),
                    "first_origin": w.start, "last_origin": w.end, "model": model,
                    "train_days": (w.start - horizon - int(data["block"].min())) // BLOCKS_PER_DAY + 1,
                    "n_test": len(test), "positive_rate": float(y_te.mean()), "base_rate": base_rate,
                    **_scores(y_te, p, base),
                })
            keep.append(test[["block", "netuid", "uid"]].assign(horizon=hname, gbm=probs["gbm"]))
            print(f"panel {hname} {w.label()}: rate {y_te.mean():.3f} " + " ".join(
                f"{r['model']}={r['brier_skill']:+.3f}/{r['auc']:.3f}" for r in rows[-4:]), flush=True)
    return rows, pd.concat(keep, ignore_index=True)


def deployed_model(wins: list[Window], gbm: pd.DataFrame) -> list[dict[str, object]]:
    """The miners' light logistic model on the instances the subnet draws, replayed from
    the cached snapshots with the miner's own `trend` strategy."""
    registry = load_registry(REGISTRY).registry
    view = ParquetSource(RAW, clock=BlockClock(genesis_time=0.0), candidates=60)
    rows: list[dict[str, object]] = []
    for hname in HORIZONS:
        spec = next(s for s in registry.families if s.id == f"prune_{hname}")
        family = build_family(spec, registry, frozenset())
        assert isinstance(family, Prune)
        strategy = Trend()
        for w in wins:
            records: list[dict[str, object]] = []
            for origin in range(w.start, w.end + 1, BLOCKS_PER_DAY):
                for instance in family.instances(view, origin):
                    pruned = family.outcome(view, instance, origin)
                    slot = strategy.forecast(family, view, instance, origin)
                    if pruned is None or not isinstance(slot, Prob):
                        continue
                    reference = family.reference(view, instance, origin)
                    records.append({
                        "block": origin, "netuid": instance.netuid, "uid": instance.uid,
                        "y": int(pruned), "light": slot.p,
                        "b1": reference.p if isinstance(reference, Prob) else math.nan,
                    })
            frame = pd.DataFrame(records)
            frame = frame.merge(gbm[gbm["horizon"] == hname].drop(columns="horizon"),
                                on=["block", "netuid", "uid"], how="left")
            base_rate = _trailing_rate(family, view, w.start)
            y = frame["y"].to_numpy()
            columns = {"base rate": None, "B1 bucket rate": "b1",
                       "light logistic (deployed)": "light", "gbm": "gbm"}
            for model, column in columns.items():
                part = frame if column is None else frame[frame[column].notna()]
                if part.empty:
                    continue
                yy = part["y"].to_numpy()
                base = np.full(len(part), base_rate)
                p = base if column is None else part[column].to_numpy(dtype=float)
                rows.append({
                    "universe": "deployed instances", "horizon": hname, "window": w.label(),
                    "first_origin": w.start, "last_origin": w.end, "model": model,
                    "train_days": math.nan, "n_test": len(part), "positive_rate": float(yy.mean()),
                    "base_rate": base_rate, **_scores(yy, p, base),
                })
            print(f"deployed {hname} {w.label()}: n {len(frame)} rate {y.mean():.3f} " + " ".join(
                f"{r['model'][:14]}={r['brier_skill']:+.3f}/{r['auc']:.3f}" for r in rows[-4:]), flush=True)
    return rows


def _trailing_rate(family: Prune, view: ParquetSource, start: int) -> float:
    """The pruned share of the deployed instances over the 30 days of origins whose
    outcomes were known when the window opened: the base rate for this universe."""
    step = BLOCKS_PER_DAY
    events = total = 0
    for j in range(round(family.registry.history_blocks / step)):
        origin = start - family.horizon_blocks - j * step
        for instance in family.instances(view, origin):
            pruned = family.outcome(view, instance, origin)
            if pruned is not None:
                events += int(pruned)
                total += 1
    return events / total if total else 0.5


def summarise(frame: pd.DataFrame) -> pd.DataFrame:
    out: list[dict[str, object]] = []
    for (universe, horizon, model), group in frame.groupby(["universe", "horizon", "model"], sort=False):
        row: dict[str, object] = {"universe": universe, "horizon": horizon, "model": model,
                                  "windows": len(group)}
        for metric in ("brier_skill", "auc"):
            values = group[metric].dropna().to_numpy()
            n = len(values)
            mean = float(values.mean()) if n else math.nan
            sd = float(values.std(ddof=1)) if n > 1 else math.nan
            half = float(stats.t.ppf(0.975, n - 1) * sd / math.sqrt(n)) if n > 1 else math.nan
            row |= {f"{metric}_mean": mean, f"{metric}_sd": sd,
                    f"{metric}_min": float(values.min()) if n else math.nan,
                    f"{metric}_max": float(values.max()) if n else math.nan,
                    f"{metric}_ci_low": mean - half, f"{metric}_ci_high": mean + half}
        out.append(row)
    return pd.DataFrame(out)


def main() -> None:
    df = features(daily_panel())
    first, last = int(df["block"].min()), int(df["block"].max())
    wins = windows(first, last)
    if len(wins) < 2:
        raise SystemExit(f"only {len(wins)} walk-forward windows fit in blocks {first}..{last}")
    print(f"panel {first}..{last} ({(last - first) // BLOCKS_PER_DAY + 1} days), "
          f"{len(wins)} windows: " + ", ".join(f"{w.label()} {w.start}..{w.end}" for w in wins), flush=True)
    panel_rows, gbm = panel_models(df, wins)
    deployed_rows = deployed_model(wins, gbm)
    frame = pd.DataFrame(panel_rows + deployed_rows)
    write_table("walkforward", frame)
    write_table("walkforward_summary", summarise(frame))


if __name__ == "__main__":
    main()
