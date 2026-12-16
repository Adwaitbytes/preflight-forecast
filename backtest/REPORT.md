# Forecasting-subnet go/no-go backtest

Author: Adwait Keshari. Data read 2026-12-15 from `wss://archive.chain.opentensor.ai:443`, read-only;
extended back to 90 days on 2026-12-16 for the walk-forward evaluation.

## Bottom line

**Go, but build the subnet around prune risk.** Prune risk is the only target that is clearly
forecastable beyond simple baselines at both horizons, and good and mediocre models
differ by a wide margin. Registration cost and pay per seat are near-persistent. They have
some skill only as 1-day quantile forecasts, and at 7 days nothing beat persistence.

| Target | 1 day | 7 days | Verdict |
|---|---|---|---|
| **Prune risk** (UID replaced within h) | Brier skill **+0.39** (8 weekly windows, range +0.34 to +0.44), AUC **0.943** | Brier skill **+0.44** (8 weekly windows, range +0.37 to +0.50), AUC **0.901** | **FORECASTABLE** |
| Registration cost `Burn` | point +5.6% [2.2, 9.1]; pinball +19% [16, 22] vs per-subnet band | point: best is persistence; pinball +2% [−0.2, 4] | **WEAK** (1-day quantiles only) |
| Pay per seat (TAO/day, non-owner seat) | point −1% (none); pinball +14% [9, 20] | point: best is persistence; pinball loses to the pooled band (−9%) | **WEAK** at 1 day, **NOT WORTH IT** at 7 days |
| Per-UID incentive share (paid seats) | point +2.1% [1.3, 2.9] | point +12.6% [11.0, 14.4] | **WEAK** |
| Emission share, owner/burn share, alpha spot price | at most +3% point skill, CIs straddle 0 | negative | **NOT WORTH IT** |
| Alpha moving price | point +24% [20, 31] | negative | **NOT WORTH IT** (the skill is just knowing its moving-average formula) |

Prune risk is the gradient-boosting mean over eight non-overlapping 7-day walk-forward test
windows on 90 days of data (see "Walk-forward"). Elsewhere, brackets are 95% day-block
bootstrap intervals on the single 14-day split. "Point" means MAE skill against
persistence. "Pinball" means pinball-loss skill of gradient-boosted quantile forecasts
against persistence with an empirical error band.

**Use these targets:** (1) 7-day prune risk as the main target; (2) 1-day prune risk;
(3) optionally, a 1-day quantile forecast of `Burn` at low weight. Do not use pay per seat,
prices or emission share.

## Data actually collected

- **Source.** One `SubnetInfoRuntimeApi.get_all_metagraphs` call per block. It returns every
  subnet's Burn, pool reserves (`SubnetTAO`, `SubnetAlphaIn`), `SubnetMovingPrice`, emission
  terms, and per-UID hotkey, Incentive, Emission, Dividends, BlockAtRegistration, stake and
  LastUpdate.
- **Cached.** 263 snapshots (526 parquet files) in `data/raw/`.
- **Used for modelling.** The unbroken 6-hour grid ending at head: **166 snapshots, blocks
  9,425,700 to 9,722,700 (41.25 days, about 3 Nov to 15 Dec 2026)**.
  - The plan was 60 days at 6-hour spacing. The archive first rate-limited WebSocket
    connections (HTTP 429), then exhausted our historical-read budget (`budget_exhausted`).
  - 53 of the 241 planned 60-day grid points are missing, all older than block 9,425,700.
  - The older scattered blocks and the denser 3-hourly blocks from the last 16 days are
    cached but not used, because the lag features need an evenly spaced series.
- **Subnets.** 138 netuids; 128 to 138 present per snapshot (root excluded). Ten netuids were
  re-registered during the window: 7, 26, 35, 47, 57, 78, 84, 99, 109, 113.
- **Rows.**
  - Subnet panel: 21,640 (block × netuid).
  - UID panel: 5,321,401 (block × netuid × uid).
  - Per-UID models use daily origins: 1-day horizon 845k training rows (subsampled) and
    466k test rows; 7-day horizon 641k and 264k.
- **Owner hotkeys.** `SubnetOwnerHotkey` was read once at head (block 9,723,361) because the
  archive budget had run out. It is applied to the whole window.
- **Extension to 90 days (2026-12-16).** The archive served history again, so `fetch.py`
  filled the 6-hour grid back to block 9,074,700: 173 new reads over one connection,
  sequentially, in 40 minutes, with no 429 and no budget refusal (`data/fetch4.log`). The
  unbroken grid is now **361 snapshots, blocks 9,074,700 to 9,722,700 (90 days, about
  16 Sep to 15 Dec 2026)**: 46,600 subnet rows and 11.1 million UID rows.

The single-split tables below (Method, Results, Answers) were computed on this 41-day panel;
`build.py --max-days 41.25` rebuilds it. The walk-forward section uses the 90-day panel.

## Method

- **Time split.** The last 14 days are the test set: origins from block 9,621,900. Training
  origins end one horizon before the test set starts, so no training target overlaps it.
  Every feature uses only snapshots at or before the origin.
- **Continuous targets.**
  - Each target is modelled as z = log(x + ε) and predicted as the change z(t+h) − z(t), so
    persistence is a zero forecast and log-MAE reads as typical relative error.
  - Models: persistence, 1-day and 7-day means, 7-day trend, ridge, and gradient boosting
    (`HistGradientBoostingRegressor` with absolute-error loss).
  - Features: lags and changes over 6h/1d/3d/7d, distance from rolling means, volatility,
    fraction of flat steps, the cross-subnet average change, burn relative to its min and
    max, price changes, fill, paid fraction, registrations in the last 1 and 7 days, immunity
    period, subnet age, owner share and top share.
- **Quantile forecasts.**
  - Gradient-boosted quantile regression at levels 0.05, 0.1, 0.25, 0.5, 0.75, 0.9 and 0.95.
  - Compared with two baselines: persistence plus the pooled empirical error quantiles from
    training, and persistence plus each subnet's own error quantiles.
  - The score is mean pinball loss over the levels, which is a discrete approximation of CRPS.
- **Prune label.** 1 if `BlockAtRegistration` or the hotkey at (netuid, uid) differs at t+h.
  A re-registration always moves `BlockAtRegistration` past t, so comparing the two
  endpoints misses nothing in between.
  - Base rate: the training rate.
  - Rule: follows the chain's pruning order (`get_neuron_to_prune`): among UIDs that are
    neither immune nor the owner, the lowest emission goes first. The score is expected
    registrations over the horizon (last week's rate) divided by the UID's position from the
    bottom, calibrated with a one-feature logistic.
  - Models: logistic regression and gradient boosting on about 22 features: incentive now,
    yesterday, 7-day mean and max; age; immunity and how long it has left; staleness of
    LastUpdate; stake; owner; validator permit; subnet registrations in the last 1 and 7
    days; burn; fill; emission rank among prunable UIDs.
- **Confidence intervals.** Ratio of summed losses, resampled over whole test days (500
  draws).

## Results

All tables are in `results/*.md` and `results/*.csv`.

### Prune risk (`results/prune.md`)

| Horizon | Model | Brier | Brier skill [95% CI] | Log loss | AUC | Precision at k |
|---|---|---|---|---|---|---|
| 1d (rate 3.4%) | base rate | 0.0334 | 0 | 0.151 | 0.500 | 0.01 |
| | rule | 0.0321 | 0.037 [0.027, 0.046] | 0.139 | 0.706 | 0.22 |
| | logistic | 0.0283 | 0.151 [0.141, 0.162] | 0.114 | 0.851 | 0.33 |
| | gbm | **0.0220** | **0.342 [0.316, 0.366]** | **0.081** | **0.947** | **0.53** |
| 7d (rate 15.3%) | base rate | 0.1313 | 0 | 0.434 | 0.500 | 0.05 |
| | rule | 0.1102 | 0.161 [0.146, 0.174] | 0.370 | 0.754 | 0.49 |
| | logistic | 0.0909 | 0.308 [0.283, 0.335] | 0.319 | 0.879 | 0.61 |
| | gbm | **0.0770** | **0.414 [0.396, 0.433]** | **0.251** | **0.917** | **0.63** |

Precision at k: the share of true replacements among the k highest-scored UIDs, where k is
the number of actual replacements.

### Registration cost, `Burn` (log space; `results/continuous.md`)

| Horizon | Unchanged over h | Persistence log-MAE | Best other point model | gbm pinball skill vs pooled band | vs per-subnet band | gbm 90% coverage |
|---|---|---|---|---|---|---|
| 1d | 79% | 0.122 | gbm 0.115 (+5.6% [2.2, 9.1]) | +0.28 [0.25, 0.30] | +0.19 [0.16, 0.22] | 0.94 |
| 7d | 76% | 0.261 | none; the 1-day mean is −2%, gbm −95% | −0.26 | +0.02 [−0.00, 0.04] | 0.91 |

### Pay per seat (TAO/day per non-owner seat)

| Horizon | Unchanged | Persistence log-MAE (median abs error) | gbm | ridge | gbm pinball skill vs pooled band | vs per-subnet band |
|---|---|---|---|---|---|---|
| 1d | 14% | 0.183 (0.007) | 0.185 (−1.1% [−1.9, −0.5]) | 0.314 | +0.15 [0.08, 0.20] | +0.14 [0.09, 0.20] |
| 7d | 13% | 0.462 (0.042) | 0.887 (−92%) | 0.846 | −0.09 [−0.13, −0.05] | +0.14 [0.13, 0.15] |

The median error is under 1% a day, while the mean is driven by rare jumps: subnets
switching emission to the burn UID, or price moves.

### Per-UID incentive share (`results/uid_incentive.md`, basis points of the subnet's miner pool)

| Horizon | Subset | Persistence MAE | 7-day mean | ridge | gbm (skill [CI]) | gbm pinball skill vs pooled band |
|---|---|---|---|---|---|---|
| 1d | all seats (83% unchanged) | 13.9 | 21.1 | 19.5 | 13.7 (+1.5% [1.0, 2.1]) | n/a |
| 1d | paid at t | 55.6 | 70.2 | 63.2 | 54.5 (+2.1% [1.3, 2.9]) | +0.32 [0.30, 0.33] |
| 7d | all seats | 27.3 | 29.8 | 34.4 | 25.0 (+8.6% [7.6, 9.7]) | n/a |
| 7d | paid at t | 101.8 | 91.7 | 93.6 | 88.9 (+12.6% [11.0, 14.4]) | +0.43 [0.42, 0.45] |

### Other quantities (gbm point skill against persistence)

| Target | 1d point skill | 1d pinball vs per-subnet band | 7d point skill |
|---|---|---|---|
| Emission share | −4.3% [−9.4, −0.3] | +0.13 [0.10, 0.17] | −7.7% |
| Owner/burn share of miner incentive | +2.7% [−0.2, 6.3] | +0.17 [0.12, 0.21] | −4.9% |
| Alpha spot price | −1.7% [−4.5, 0.9] | +0.06 [0.03, 0.09] | −144% |
| Alpha moving price | +24% [20, 31] | +0.02 [−0.04, 0.07] | −262% |

## Walk-forward (90 days, eight weekly test windows)

The single split above leaves 7-day prune risk with one or two independent test weeks. This
section replaces that claim with a distribution. `walkforward.py`, on the 90-day panel:

- **Windows.** Eight consecutive, non-overlapping 7-day windows of daily origins, W1
  (origins from block 9,276,300, about 14 Oct) to W8 (to block 9,672,300, about 8 Dec). The
  last ends at the latest origin whose 7-day outcome is known; both horizons use the same
  windows.
- **Training.** Every model is refitted for each window on all earlier origins whose
  outcomes resolved before the window opens: training origins end one horizon before it.
  W1 trains on 22 days of 7-day origins (28 of 1-day), W8 on 71 (77). Features, labels,
  models and hyperparameters are those of `uid_models.py`; the base rate is the training
  rate.
- **Scores.** Brier skill against that base rate, and AUC, per window. The summary gives the
  mean, the standard deviation across windows, the range, and a t interval of the mean
  (7 degrees of freedom).

### All occupied UIDs (`results/walkforward.md`, `results/walkforward_summary.md`)

Brier skill per window (AUC in the summary rows):

| Horizon | Model | W1 | W2 | W3 | W4 | W5 | W6 | W7 | W8 | Mean ± sd [95% t] | AUC mean (range) |
|---|---|---|---|---|---|---|---|---|---|---|---|
| 1d | chain rule | .03 | .04 | .03 | .02 | .02 | .04 | .02 | .03 | +0.028 ± 0.008 [0.021, 0.035] | 0.692 (0.648–0.720) |
| | logistic | .16 | .18 | .18 | .15 | .19 | .06 | .03 | .14 | +0.135 ± 0.057 [0.087, 0.183] | 0.869 (0.835–0.889) |
| | gbm | **.36** | **.42** | **.41** | **.40** | **.44** | **.38** | **.34** | **.35** | **+0.386 ± 0.033 [0.358, 0.414]** | **0.943 (0.930–0.949)** |
| 7d | chain rule | .20 | .19 | .14 | .15 | .13 | .18 | .19 | .15 | +0.165 ± 0.026 [0.143, 0.187] | 0.729 (0.682–0.755) |
| | logistic | .45 | .42 | .35 | .39 | .34 | .37 | .37 | .28 | +0.370 ± 0.051 [0.327, 0.413] | 0.869 (0.827–0.895) |
| | gbm | **.49** | **.47** | **.40** | **.50** | **.42** | **.37** | **.45** | **.43** | **+0.441 ± 0.045 [0.404, 0.479]** | **0.901 (0.866–0.922)** |

Positive rate per window: 3.6% to 4.9% at 1 day, 14.9% to 21.3% at 7 days.

- **The verdict holds.** Gradient boosting beats logistic regression in every window at
  both horizons (in 7-day W6 only by 0.007), and logistic beats the chain rule in every
  window. The ordering rule < logistic < gbm is stable week to week.
- **The 7-day number was not inflated by the short test.** The single split's +0.41 sits
  inside the walk-forward range (+0.37 to +0.50); the mean is +0.44. Its AUC of 0.917 was
  near the top of the walk-forward range; the mean AUC is 0.90.
- **The honest spread is about ±0.05.** Week to week, 7-day skill moves with a standard
  deviation of 0.045 for gradient boosting and 0.05 for logistic regression. The single
  split's bootstrap interval (±0.02) was too narrow for a single week, as suspected. The
  eight-week mean is known to about ±0.04.
- **Logistic regression at 1 day is the unstable one** (+0.03 to +0.19): with rare positives
  and heavy-tailed features its calibration drifts, which gradient boosting absorbs.

### The deployed model (the miners' light logistic regression)

The model the testnet miners run (`src/forecast/prune_model.py` through the `trend`
strategy) was replayed from the cached snapshots with the miner's own code, on the instances
the subnet actually asks about: under `registry/testnet.json`, the 8 UIDs first in the
pruning order on each of the 10 full subnets with the most pool TAO, 80 per origin and
560 per window. As a miner does, it refits daily on the trailing 30 days (at most 6,000
rows). On the same instances, the panel's gradient boosting and the validators' baseline B1
(the smoothed same-bucket prune rate) are scored too. The base rate is the pruned share of
this universe over the trailing 30 days.

| Horizon | Model | W1 | W2 | W3 | W4 | W5 | W6 | W7 | W8 | Mean ± sd [95% t] | AUC mean (range) |
|---|---|---|---|---|---|---|---|---|---|---|---|
| 1d | B1 bucket rate | .00 | .00 | .00 | .00 | .00 | .00 | −.01 | .00 | −0.001 ± 0.003 | 0.473 (0.409–0.500) |
| | **light logistic (deployed)** | .92 | .87 | .79 | .75 | .61 | .12 | .55 | .69 | **+0.66 ± 0.25 [0.45, 0.87]** | 0.933 (0.717–0.996) |
| | gbm | .93 | .88 | .66 | .87 | .66 | .24 | .60 | .82 | +0.71 ± 0.22 [0.52, 0.89] | 0.951 (0.739–0.999) |
| 7d | B1 bucket rate | n/a | −.01 | .00 | .00 | .01 | .00 | .00 | −.01 | −0.003 ± 0.007 (7 windows) | 0.479 (0.454–0.513) |
| | **light logistic (deployed)** | .43 | .75 | .72 | .56 | .35 | .09 | .43 | .55 | **+0.48 ± 0.21 [0.31, 0.66]** | 0.906 (0.746–0.972) |
| | gbm | .75 | .66 | .60 | .61 | .49 | .34 | .57 | .63 | +0.58 ± 0.12 [0.48, 0.69] | 0.933 (0.860–0.991) |

Positive rate per window: 6.2% to 16.1% at 1 day, 15.0% to 33.6% at 7 days. B1 has no
7-day value in W1 because 30 days of resolved history did not exist yet.

- **The deployed model beats the scoring baseline in every window at both horizons.** B1 is
  no better than the base rate (its skill is within ±0.01 of zero), so anything that reads
  the pruning order and registration pressure clears it easily. Skill is much higher here
  than on all UIDs because these instances are the ones at the prune line, where the chain's
  own order explains most of what happens.
- **It is also much less stable.** 560 instances on 10 subnets make each window hinge on a
  few subnets' registration bursts. W6 (about 18 to 24 Nov) is the bad week for every model:
  the deployed model falls to +0.12 at 1 day and +0.09 at 7 days, gradient boosting to +0.24
  and +0.34.
- **There is room above it.** Gradient boosting on the same instances is ahead by about
  0.05 at 1 day and 0.10 at 7 days on average, and its worst 7-day week (+0.34) is far better
  than the light model's (+0.09). That gap is what a dedicated miner can earn.
- Scale note: these skills are against the trailing base rate on 560 instances per window;
  the simulator's +0.37 on 7-day prune risk (README) is scored against the stronger of the
  two baselines over its own replay schedule, and sits inside this range.

## Answers

**(a) Is 7-day prune risk still forecastable? Yes.**
- At 7 days, gradient boosting reaches Brier skill **+0.41 [0.40, 0.43]**, AUC **0.917** and
  log loss 0.251, against 0.434 for the base rate. The base rate is 15.3%.
- Logistic regression reaches +0.31 and AUC 0.88. The chain's own pruning rule reaches
  +0.16 and AUC 0.75.
- The 1-day result is consistent: +0.34 [0.32, 0.37], AUC 0.947.
- The single split's 7-day test had only 8 daily origins, about one to two independent
  weeks, so its interval was too narrow. The walk-forward evaluation on 90 days replaces
  it: over **eight** non-overlapping weekly test windows, gradient boosting's 7-day Brier
  skill is **+0.44 on average, standard deviation 0.045, range +0.37 to +0.50**, AUC 0.87
  to 0.92. Its worst week is still above logistic regression's average and far above the
  chain rule's best week.

**(b) Are burn and pay per seat worth including as probabilistic targets?**
- **Burn, 1 day: marginally yes.** Quantile forecasts beat a per-subnet persistence band by
  19% [16, 22] in pinball loss, with 94% coverage of the 90% interval.
- **Burn, 7 days: no.** The gain is +2% [−0.2, 4], and the point forecasts lose.
- **Pay per seat, 1 day: weak.** +14% [9, 20] pinball skill, but no point skill. The skill is
  mostly about predicting how wide the interval should be (volatility), not where the
  value goes.
- **Pay per seat, 7 days: no.** It loses to the pooled band.
- Neither has a real "where it goes" signal: Burn stays exactly unchanged over a day in 79%
  of cases. As a low-weight secondary target, 1-day Burn quantiles are defensible. Pay per
  seat should be dropped.
- Pay per seat also depends on alpha price, and price had no forecastable skill.

**(c) How much spread in skill is there between models (the room for miners)?**
- **Prune risk has a lot of room.**
  - At 1 day, the rule gets Brier skill 0.04, logistic 0.15 and gradient boosting 0.34. The
    gradient-boosting vs logistic gap is 0.19, with a per-day standard deviation of 0.04.
  - At 7 days, the rule gets 0.16, logistic 0.31 and gradient boosting 0.41.
  - AUC runs from 0.71 to 0.95.
  - These are simple off-the-shelf models, so a dedicated miner can probably do better.
- **The continuous targets have almost no room.**
  - Every reasonable point model sits within about ±5% of persistence at 1 day.
  - Smarter-looking models (ridge, trend, 7-day mean) are 10–200% worse than persistence.
  - At 7 days every model lost to persistence: there is too little history for the models
    to learn from, and changes over a week are dominated by rare jumps.
  - The only consistent spread there is in quantile calibration, about 15–30% pinball skill.
- Per-UID incentive has modest room: 2% at 1 day and 13% at 7 days.

**(d) Suggested BETA for the softmax.**
- Assume a miner's weight is proportional to exp(BETA × S), where S is its Brier skill
  against the base rate over a rolling scoring window.
- The ratio of two miners' weights is then exp(BETA × ΔS).
- From `results/prune_daily_skill_summary.md`:
  - real gaps between models are 0.12 to 0.19 Brier skill;
  - pure noise in one day's gap has a standard deviation of 0.03 to 0.04;
  - over a 7-day window the noise is about 0.015, assuming days are independent.
- **Recommendation: BETA = 15 on a 7-day rolling Brier skill.**
  - A real 0.19 gap gives about a 17× weight ratio, and a 0.10 gap about 4.5×.
  - One noise standard deviation (0.015) moves weights by only about 1.25×.
- If scoring on a single day, use BETA of about 8–10. That keeps noise near 1.4× while a
  0.19 gap is still about 5–7×.
- Do not go above about 25. Above that, day-to-day noise starts reshuffling the ranking.

## Limitations, stated plainly

- **Single split on 41 days.** The continuous-target and per-UID incentive tables still rest
  on one 14-day split of the 41-day panel. Prune risk, the target the subnet uses, now has
  the 90-day walk-forward evaluation with eight weekly windows; the rest were not rerun.
- **Walk-forward windows are not fully independent.** Their test origins do not overlap, but
  a 7-day outcome of one window's last origins runs into the next window, the training
  sets are nested, and eight weeks of one season still cannot show how skill moves with a
  regime change (a burn spike, a dTAO rule change).
- **Owner hotkeys come from head**, now over 90 days, so ownership that changed in the window
  is attributed to today's owner. Some subnets burn through a UID that is not the owner's
  hotkey; SN7 UID 212 and SN104 UID 11 hold 100% of incentive. Those UIDs count as miners,
  so pay per seat is overstated on such subnets. The verdict for pay per seat would not get
  better with that fixed.
- **Miner pool is reconstructed.** It is derived as emission ÷ incentive share on pure-miner
  UIDs (≈ 0.50 of UID emission, checked) and valued at spot price.
- **Gradient boosting at 7 days overfits.** It was trained on about 13 days of origins. A
  longer history might lift the 7-day continuous results above persistence. It is unlikely
  to lift them far, given the 1-day results.
- **Part of prune risk follows chain rules.** Immunity and the lowest-emission rule are
  mechanical, but the rule alone only reaches AUC 0.65 to 0.76 across the walk-forward windows. The rest of the skill comes
  from registration pressure, staleness and incentive dynamics, which is where miners would
  compete.
- **Manipulation.** A miner could try to make its own forecast come true by registering keys
  to push UIDs out. That costs the burn per registration, so it is expensive. The validator
  design should still score on many UIDs at once and cap each miner's influence.

## Files

All under `/Users/adwaitkeshari/Desktop/bittensor/preflight-forecast/backtest/`.
Run every script from `../preflight` with `uv run python ../preflight-forecast/backtest/<script>`.

- `fetch.py`: per-block metagraph fetch with a parquet cache. One long-lived connection per
  process, sequential reads, a 65 s pause on 429, retries of failed blocks only, and a clean
  stop that keeps the cache when the archive answers `budget_exhausted`.
- `fetch_owners.py`: daily `SubnetOwnerHotkey` reads. Not used in the end because the
  archive budget ran out; `data/owners.parquet` is a single read at head.
- `build.py`: builds `data/subnet_panel.parquet` and `data/uid_panel.parquet`.
- `common.py`: split, metrics, bootstrap.
- `continuous.py`, `uid_models.py`, `beta.py`: the single-split backtests.
- `walkforward.py`: the rolling-origin prune evaluation, including the miners' deployed
  model replayed with the miner's own code. Writes `results/walkforward.*` and
  `results/walkforward_summary.*`.
- `results/`: every table as CSV and Markdown.
- `data/raw/`: 526 cached snapshot files. `data/fetch*.log`: fetch logs, including the 429
  and budget failures.
