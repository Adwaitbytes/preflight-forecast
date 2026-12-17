# Preflight Forecast

**A Bittensor subnet that pays miners to forecast which UIDs get pruned next, scored against the chain itself.**

[![ci](https://github.com/Adwaitbytes/preflight-forecast/actions/workflows/ci.yml/badge.svg)](https://github.com/Adwaitbytes/preflight-forecast/actions/workflows/ci.yml)

Track 1, Build a Subnet. 2026 Bittensor Global Hackathon. Built by Adwait Keshari ([@Adwaitbytes](https://github.com/Adwaitbytes)).

| | |
|---|---|
| Testnet deployment | **NETUID 726**, live on testnet (runbook: [docs/TESTNET.md](docs/TESTNET.md)) |
| Run a miner | [docs/MINING.md](docs/MINING.md): netuid 726 in about 15 minutes, no GPU or open port |
| Demo video | **Coming soon.** A Forecast demo will be linked here. Until then, the [Preflight product video](https://drive.google.com/file/d/1h2e8JKmDZNxMYGIeYhRd8QaqjNFUZslB/view?usp=sharing) shows the existing tool this subnet plugs into. |
| Public forecast board | [adwaitbytes.github.io/preflight-forecast/board](https://adwaitbytes.github.io/preflight-forecast/board/) (built by `scripts/board.py`; today from the localnet run) |
| Mechanism spec | [docs/MECHANISM.md](docs/MECHANISM.md) |
| Backtest | [backtest/REPORT.md](backtest/REPORT.md) |
| Pitch and go-to-market | [docs/PITCH.md](docs/PITCH.md) |
| Where each judging criterion is evidenced | [docs/JUDGING.md](docs/JUDGING.md) |
| Pre-existing work | See [Disclosure](#disclosure). Only this repo is submitted as new work. |

---

## The problem

Every UID on Bittensor can be replaced by a new registration once its immunity ends. On a full subnet the chain replaces the non-immune UID with the lowest emission. Over the 41 days of mainnet in our backtest, **15.3% of UIDs changed hands within a 7-day window** and 3.4% within a single day ([backtest/REPORT.md](backtest/REPORT.md), prune table).

Losing a UID means losing the registration burn and the seat's future earnings. Explorers show where a UID sits in the pruning order, but a rank is not an answer to "how likely is this UID to be gone next week?", and no public tool scored such odds against what actually happened.

## What is new, and what is not

Prune ranks and deregistration flags are already public: Taostats, TAO.app and subnet-doctor show where a UID sits in the pruning order. drand timelock sealing is already used by subnets 6 (Numinous), 123 (MANTIS) and 89, and Brier or CRPS skill over a reference forecast is used by Numinous and Synth. We do not claim any of those. What Preflight Forecast adds:

- **Scored probabilistic odds.** A calibrated probability that a UID is gone within 1 or 7 days, scored after the fact, where the public tools show a rank or a flag.
- **The chain as the judge.** Every outcome is a read of public chain state at a block fixed in advance: no oracle, no labels.
- **Skill over free baselines.** Miners are paid only for beating the stronger of the trailing prune rate of the UID's rank and the lagged miner consensus, which is still sealed when a round closes, so nobody can submit it.
- **Burn quantiles.** A 1-day quantile forecast of each subnet's registration burn, at low weight.

## The commodity: prune-risk forecasts

A probability, per UID, that the hotkey holding it loses it within 1 day or 7 days, plus a low-weight 1-day quantile forecast of each subnet's registration burn. Who pays for that:

| Customer | Question they ask | Why a forecast is worth money |
|---|---|---|
| Miners and mining operators | Is my UID about to be pruned? Is this subnet worth a registration? | Avoids burns on seats that will not last; times registrations and deregistrations |
| Stakers | Which subnets are churning their miners? | Churn is a leading signal of subnet health |
| Validators | Where are seats turning over? | Planning where to run and which miners to expect |
| Incubators and funds | Which subnets keep their miners? | Due diligence across 128+ subnets in one feed |

Demand is already visible: one outside integration has called Preflight's "should I mine this subnet?" endpoint about 2,000 times since 9 November 2026 ([docs/MECHANISM.md](docs/MECHANISM.md), section 8.2).

## Already in users' hands: Prune Radar

The commodity ships today. **Prune Radar** in Preflight ([preflight-lemon.vercel.app/radar](https://preflight-lemon.vercel.app/radar)) shows per-UID prune risk for any subnet, with the API `/v1/forecast/prune/{network}/{netuid}`, the Telegram command `/risk`, the MCP tool `prune_risk`, a prune-risk block in Doctor reports and watch alerts at 50%. It was added during the hackathon (Preflight commit `3caa06a`, 15 December 2026) as this subnet's first consumer. Today it runs a reference model; when the subnet is live, the miners' consensus replaces it.

![Prune Radar on SN19](docs/img/prune-radar-sn19.png)

Its held-out metrics on mainnet: 7-day Brier skill **+0.435** [0.416, 0.454], AUC 0.926; 1-day **+0.301** [0.287, 0.314], AUC 0.939. It runs hot at 7 days: its forecasts summed to 47,270 expected prunes against 40,362 seats actually pruned. Calibration of exactly that kind is what the subnet's proper scores pay miners to fix.

## Why Bittensor

Prune risk is a problem where better models win by a wide margin, and where no single model is the last word. On 90 days of mainnet, over eight weekly walk-forward test windows, the spread between ordinary models is large and holds in every week ([backtest/REPORT.md](backtest/REPORT.md), "Walk-forward"):

| 7-day prune risk | Brier skill vs base rate, mean ± sd over 8 weeks (range) | AUC (mean) |
|---|---|---|
| The chain's own pruning rule | 0.165 ± 0.026 (0.13 to 0.20) | 0.729 |
| Logistic regression | 0.370 ± 0.051 (0.28 to 0.45) | 0.869 |
| Gradient boosting | **0.441 ± 0.045** (0.37 to 0.50) | **0.901** |

Those are off-the-shelf models with about 22 features. The gap from the rule to gradient boosting is the room miners compete in, and the best miners will add signals we did not use. A subnet turns that into a running competition with a public, verifiable score, instead of one team's model that stops improving.

Validators need no trust and no private data: the truth is public chain state. A validator needs only a lite node: it records the state it will need while that state is at the head, and resolves from its own store (MECHANISM.md 6.3).

## How it works

Miners never serve an axon and validators never query one. Every forecast goes through the chain, sealed with drand timelock encryption inside an on-chain commitment.

```mermaid
flowchart LR
    A["Round opens: instance set fixed at block O_r"] --> B["Miner forecasts and seals with drand timelock"]
    B --> C["set_commitment on the subnet"]
    C --> D["Cutoff C_r: validator snapshots all commitments"]
    D --> E["drand round published: validator decrypts locally"]
    E --> F["Horizon passes: truth from state the validator recorded at the head"]
    F --> G["Score: Brier and pinball skill vs free baselines"]
    G --> H["Gate, pool duplicates, softmax"]
    H --> I["SetWeights with commit-reveal"]
```

1. **Commit.** At the start of round `r`, the instances to forecast are fixed from chain state, so every miner knows the question. A miner builds a compact binary payload (MECHANISM.md 3.4), binds it to its hotkey, the netuid, the round and the registry hash, seals it with `bittensor.timelock` and submits one `Commitments.set_commitment`.
2. **Cutoff.** At block `C_r` the validator snapshots `CommitmentOf` and admits only commitments that pass checks S1 to S6 (registered, inside the window, one field of at most 960 bytes, opening inside the embargo, no replayed ciphertext).
3. **Reveal.** Once drand publishes the round, every validator rebuilds the envelope from chain fields and decrypts it locally. No miner has to reveal anything, so nobody can withhold a reveal.
4. **Resolve.** When the horizon has passed and the block is final, the validator reads the outcome from mainnet state it recorded itself from a lite node, so no archive is needed.
5. **Score.** Per family, ratio-of-sums skill against a public baseline, `1 - sum(miner loss) / sum(baseline loss)`, with Brier loss for probabilities and pinball loss for quantiles, over a 7-day window (28 testnet rounds).
6. **Weights.** Miners that pass the burn-in and significance gate share weight through a softmax over skill. If nobody beats the baseline, all weight goes to the owner UID, which burns it.

## Mechanism summary

The full specification is [docs/MECHANISM.md](docs/MECHANISM.md). The short version:

- **Pay only for what the chain cannot compute yet.** Baseline B1 is persistence (quantiles) or the trailing prune rate for the instance's rank bucket (probabilities). Baseline B2 is the lagged median of last round's revealed forecasts. Each window uses whichever was stronger, so copying anything public scores about zero.
- **Proper scores.** Brier and pinball are strictly proper per instance, and the ratio-of-sums skill is a positive affine transform of each loss, so reporting your true belief is optimal.
- **Abstaining costs.** A missing slot scores twice the baseline loss, so a miner cannot cherry-pick easy instances.
- **Eligibility.** At least `N_MIN` resolution rounds with a 1-day family (3 on testnet, 5 in production), coverage of at least 0.8, and skill above `max(0.005, 1.0 x SE)`, where SE is the standard error over rounds.
- **Weights.** `w_i ∝ exp(BETA x S_i)` over eligible miners, with BETA = 15 on a 7-day window as the backtest recommends: a real 0.19 skill gap gives about a 17x weight ratio, while one standard deviation of noise moves weights only about 1.25x (REPORT.md, answer (d)).
- **Families** (`registry/testnet.json`, `registry/v1.json`): 7-day prune risk (weight 0.6), 1-day prune risk (0.3), 1-day burn quantiles (0.1); pay per seat is disabled, as the backtest advises. Prune instances are the 8 UIDs nearest the prune line on each of the 10 full subnets with the most pool TAO, so a round has at most 160 probability slots, not every UID on the network.
- **Window.** 7 days in both registries: 28 rounds of 1,800 blocks on testnet, 7 rounds of 7,200 blocks in production.
- **Determinism.** Every sum runs in a fixed order through `math.fsum`, so two honest validators produce the same score table bit for bit. Each validator hashes every settled round's score table, logs it, and commits it on chain with the round number; `scripts/recompute_round.py <round>` rebuilds the same hash from host chain data plus the validator's snapshot set.

### Anti-gaming

| Attack | Defence | Evidence |
|---|---|---|
| Copying another miner in the same round | Payloads are timelocked until one round after the cutoff; S4 rejects anything readable earlier | `src/forecast/admission.py` |
| Replaying someone's ciphertext | The payload carries a tag over the original hotkey (V2), and identical bytes are voided (S6) | simulator `replayer`: skill -1.0, weight 0 |
| Copying last round's revealed forecasts | They are at least two rounds stale, and the lagged consensus is baseline B2 | simulator `lag-copier`: negative skill, weight 0 |
| Submitting the free baseline | Skill is about 0 or below, which fails the significance gate | simulator `persistence`: weight 0 |
| Sybils with spread-out variants | Burn per seat, same-coldkey and near-duplicate pooling, significance gate, many instances per window | simulator `sybil-1..3`: pooled into one component, weight 0 |
| Skipping hard instances | Abstaining scores twice the baseline loss; coverage must be at least 0.8 | simulator `lazy`: coverage 0.05, weight 0 |
| Weight copying by validators | Commit-reveal on weights; honest computation is cheap; copiers cannot change what miners earn | MECHANISM.md 5.3 |
| Forcing a prune to make a forecast true | Each instance is admitted only if forcing it (k + 1 registrations at an escalating burn to reach prune rank k) costs at least 3 times its marginal gain, a bound the engine confirms (measured gain 41% to 79% of it); outcomes are also voided when a host coldkey registered on the target after the open or owns the UID. With admission on, the simulated forcer paid 3.30 TAO in burns and earned nothing extra; the cost is coverage: at 1 TAO/day of host miner emission about a quarter of 1-day and a sixth of 7-day instances are admitted, and almost none at the median mainnet subnet's 11.26 TAO/day (MECHANISM.md 5.9) | `scripts/manipulation_gain.py`, `scripts/forcer.py`, `backtest/admission.py` |
| Late commitments | Not in the cutoff snapshot | simulator `late`: rejected every round |

## Results

### Backtest: is prune risk forecastable?

41.25 days of mainnet (166 six-hourly snapshots, blocks 9,425,700 to 9,722,700, 138 subnets, 5.3 million UID rows), with the last 14 days held out. Brackets are 95% day-block bootstrap intervals. Source: [backtest/REPORT.md](backtest/REPORT.md) and [backtest/results/prune.md](backtest/results/prune.md).

| Horizon | Model | Brier | Brier skill [95% CI] | Log loss | AUC | Precision at k |
|---|---|---|---|---|---|---|
| 1 day (base rate 3.4%) | base rate | 0.0334 | 0 | 0.151 | 0.500 | 0.01 |
| | chain rule | 0.0321 | 0.037 [0.027, 0.046] | 0.139 | 0.706 | 0.22 |
| | logistic | 0.0283 | 0.151 [0.141, 0.162] | 0.114 | 0.851 | 0.33 |
| | gradient boosting | **0.0220** | **0.342 [0.316, 0.366]** | **0.081** | **0.947** | **0.53** |
| 7 days (base rate 15.3%) | base rate | 0.1313 | 0 | 0.434 | 0.500 | 0.05 |
| | chain rule | 0.1102 | 0.161 [0.146, 0.174] | 0.370 | 0.754 | 0.49 |
| | logistic | 0.0909 | 0.308 [0.283, 0.335] | 0.319 | 0.879 | 0.61 |
| | gradient boosting | **0.0770** | **0.414 [0.396, 0.433]** | **0.251** | **0.917** | **0.63** |

Other findings from the same report:

- At 1 day, gradient boosting's skill never fell below +0.27 on any of the 14 test days, and it beat logistic regression by 0.19 on average ([backtest/results/prune_daily_skill_summary.md](backtest/results/prune_daily_skill_summary.md)).
- 1-day burn quantiles beat a per-subnet persistence band by 19% [16, 22] in pinball loss, with 94% coverage of the 90% interval. Worth a low weight.
- Pay per seat, prices and emission share stay close to persistence. The report recommends dropping them.
- **Walk-forward on 90 days** replaces the single split's narrow 7-day interval with a distribution over eight non-overlapping weekly test windows, each model refitted only on outcomes known before its window. Gradient boosting's 7-day skill is +0.44 ± 0.045 (range +0.37 to +0.50, AUC 0.87 to 0.92) and its 1-day skill +0.39 ± 0.033 (AUC 0.94); the order rule < logistic < gradient boosting holds in every window ([backtest/results/walkforward_summary.md](backtest/results/walkforward_summary.md)).
- **The deployed miner model**, replayed with the miner's own code on the instances the subnet asks about, beats the validators' baseline in all eight weeks: 7-day skill +0.48 ± 0.21 (range +0.09 to +0.75), 1-day +0.66 ± 0.25. Gradient boosting on the same instances is about 0.10 ahead at 7 days, the room a dedicated miner can take.

### End-to-end simulation

`scripts/simulate.py` runs the real miner and validator code against a fake host chain and drand beacon, replaying the backtest's 41-day mainnet panels (`backtest/data/*_panel.parquet`, read only) on the testnet schedule. The honest miner, `model`, runs the shipped reference strategy: a logistic prune-risk model on chain features, after the backtest's best model, fitted on its own trailing history. Every attacker in the table above runs alongside it. Output of `uv run python scripts/simulate.py` on 15 December 2026 (rounds 1 to 112, 86.9 s), with the per-actor admission summary left out:

```
window ending round 117; baselines burn_avg_1d=B1, prune_1d=B1, prune_7d=B2
 uid  miner             skill      se   cov rnds pool  weight  status
   2  model           +0.2218  0.0485  1.00   27    -  1.0000  ELIGIBLE
   3  persistence     -0.0678  0.0042  1.00   27    -  0.0000  S -0.0678 <= 0.0050
   5  lag-copier      -0.1601  0.0237  0.94   27    -  0.0000  S -0.1601 <= 0.0237
   8  sybil-2         -0.3020  0.0223  1.00   27    7  0.0000  S -0.3020 <= 0.0223
   7  sybil-1         -0.3023  0.0234  1.00   27    7  0.0000  S -0.3023 <= 0.0234
   9  sybil-3         -0.3046  0.0233  1.00   27    7  0.0000  S -0.3046 <= 0.0233
   4  lazy            -0.9268  0.0055  0.05   27    -  0.0000  coverage 0.05; S -0.9268 <= 0.0055
   6  replayer        -1.0000  0.0000  0.00   27    -  0.0000  coverage 0.00; S -1.0000 <= 0.0050
  10  late            -1.0000  0.0000  0.00   27    -  0.0000  coverage 0.00; S -1.0000 <= 0.0050
score table sha256 dd77cac85363c4e9f0375bfb839fc7902c1689508dab46fdaabd21e6dd077642

skill per family (ratio of summed losses against the baseline):
  model        burn_avg_1d -0.116  prune_1d +0.035  prune_7d +0.371
  persistence  burn_avg_1d -0.035  prune_1d +0.000  prune_7d -0.107
  lazy         burn_avg_1d -0.268  prune_1d -1.000  prune_7d -1.000
  lag-copier   burn_avg_1d -0.433  prune_1d -0.170  prune_7d -0.110
  replayer     burn_avg_1d -1.000  prune_1d -1.000  prune_7d -1.000
  sybil-1      burn_avg_1d -0.201  prune_1d -0.242  prune_7d -0.349
  sybil-2      burn_avg_1d -0.314  prune_1d -0.214  prune_7d -0.344
  sybil-3      burn_avg_1d -0.243  prune_1d -0.222  prune_7d -0.356
  late         burn_avg_1d -1.000  prune_1d -1.000  prune_7d -1.000
weights set 29 times through the host (commit-reveal on)
a second validator replaying from an empty store got the same table, bit for bit
```

The reference model beats the baseline on real data, almost all of it on 7-day prune risk (+0.37), and takes all the weight. Every copier, sybil, replayer and lazy miner ends at weight 0, and a second validator rebuilt from an empty store reached the identical table. The baseline copier lands slightly below zero because the 7-day baseline that window is B2, the lagged consensus, which no miner can submit: round r-1 only opens at the cutoff of round r. With `--no-skill` (no model miner or copiers of it) nobody passes the gate and the owner UID receives all the weight to burn; the best remaining miner is `persistence` at -0.0035. On the seeded `--synthetic` world the reference model does not beat the baseline either (prune_7d -0.401), so the owner burns there too: the replay on real mainnet state is the result that counts.

## Quick start

Needs [uv](https://docs.astral.sh/uv/) and Python 3.13.

```sh
git clone https://github.com/Adwaitbytes/preflight-forecast
cd preflight-forecast
uv sync
```

**Checks.** 418 tests pass, and ruff and strict pyright are clean (17 December 2026).

```sh
uv run ruff check
uv run pyright
uv run pytest                 # unit, property and simulation tests; chain tests are skipped
uv run pytest -m chain        # the 4 live tests: archive and testnet reads, a drand fetch
```

**Simulation, no chain needed.** About 90 seconds on the panels, 40 on the synthetic world.

```sh
uv run python scripts/simulate.py               # replays backtest/data panels if present
uv run python scripts/simulate.py --synthetic   # seeded synthetic network
uv run python scripts/simulate.py --no-skill    # no model miner: the owner burns the emission
```

The backtest data in `backtest/data/` is not in git because of its size. Without it, the simulator falls back to the synthetic world.

**Miner and validator dry runs.** Both read the live chain, print what they would send and submit nothing. No wallet is needed. Neither needs an archive. The validator reads only recent state and records what it needs into its store (`--state-window`, default 200 blocks; `--no-snapshots` reads history from an archive instead). The miner does the same: it reads mainnet through the public lite entrypoint (`--source finney`, the default), records the state its features will read on a 300-block grid into `source_cache.sqlite` (`--snapshots <file>` moves it), and serves history from there. Until it holds a day, history features are neutral (a 1-day incentive change of 0, the chain's own prune rule), so a fresh miner is weaker for its first day and a half but commits every round; `--seed-snapshots validator.sqlite` skips most of that. A slot the strategy cannot compute falls back to the baseline, then to the warm-up forecast. `--source archive` also reads the archive for blocks still missing and leaves it alone for ten minutes after a refusal. A miner started more than 200 blocks into a round commits from the next one; its dry run waits for that open.

```sh
uv run python neurons/miner.py --netuid <NETUID> --hotkey-ss58 <HOTKEY_SS58> --dry-run
uv run python neurons/validator.py --netuid <NETUID> --dry-run --once
```

Flags fall back to the environment variables `NETWORK` (host chain, default `test`), `SOURCE` (the chain being forecast: default `finney` plus snapshots for miners, `archive` for validators, which record their own snapshots either way), `NETUID`, `WALLET` and `HOTKEY`. Miner strategies: `persistence` (submits the baseline; expected weight 0), `trend` (the reference model: logistic prune risk on chain features, persistence quantiles for burn unless a trend is significant) and `lag-copy --copy-hotkey <SS58>` (a deliberate copier for the demo).

**Localnet.** `uv run python scripts/localnet_e2e.py` runs the whole subnet on a real local subtensor chain, from a fresh container to on-chain weights, in about 31 minutes. It uses drand-sealed commitments, the real neuron processes, commit-reveal weights, and the backtest's mainnet panels replayed as the source. The honest model ends with incentive 1.0; persistence, the copier, the lazy miner and the replayer end with 0. The output and every difference from testnet are in [docs/LOCALNET_RUN.md](docs/LOCALNET_RUN.md).

**Audit and board.** `uv run python scripts/recompute_round.py <round> --snapshots validator.sqlite --netuid <NETUID>` rebuilds a round's score-table hash from chain data plus the snapshot set. `uv run python scripts/board.py --store validator.sqlite --source "<where>"` exports the public board to `docs/board/` (consensus prune odds, the skill leaderboard, round hashes and a reliability chart), a static page for GitHub Pages. `uv run python scripts/manipulation_cost.py` prints the forced-prune cost numbers of MECHANISM.md 5.9 from the backtest panel; `scripts/manipulation_gain.py` checks the marginal gain bound against the engine, and `scripts/forcer.py` runs the simulator with a rational forcer, with admission off and on.

**Testnet.** Wallets, funding, subnet creation, hyperparameters, registration, the registry-hash commitment and running miners and validators are in [docs/TESTNET.md](docs/TESTNET.md), with every `btcli` flag checked against bittensor 11.3.

## Testnet deployment

| | |
|---|---|
| Network | Bittensor testnet (`wss://test.finney.opentensor.ai:443`) |
| **NETUID** | **726** (live since block 8,665,276, 15 Dec 2026) |
| Registry | **v2** since 17 Dec 2026: `registry/testnet_726_v2.json` (from the `testnet_v2.json` template), SHA-256 `89f530dd...d78eb9` committed on chain by the owner hotkey; round genesis at block 8,680,918. v1 (`testnet_726.json`, `fc7bc8cf...c3fce8`, genesis 8,669,099) ran rounds 1 to 39 |
| Target | 1-day prune risk, 80 instances a round: the 8 UIDs first in the pruning order on the 10 subnets with the most registrations over the last day, among the 20 full subnets with the most pool TAO. Rounds are 300 blocks (about an hour) |
| Neurons | UID 1 validator, UID 2 reference-model miner, UID 3 persistence (baseline copier), UID 4 lag copier, UID 5 lazy miner, each miner on its own coldkey |
| Cost | 1.0 tTAO lock and 0.85 tTAO for registrations, funding and validator stake; moving to v2 cost only the commitment fee |

**Why v2, a lesson stated plainly.** v1 asked about 12-hour prunes on the 5 subnets with the most pool TAO. Those subnets barely churn now: in its first 280 resolved prune instances **none was pruned**, so B1 sat near 0.01, could not be beaten, and the best possible honest skill was 0. Its last table before the switch: persistence and the lazy miner at 0.000 (pooled as near-duplicates), the lag copier at −0.67, the reference miner at −0.39 (coverage 0.67 after network stalls), no miner eligible, the owner burning the emission. Replaying v1's exact rule on the 90-day mainnet panel reproduces it: a 2.2% event rate and honest skill −0.17. v2 was validated offline on the same panel before it went live (`backtest/testnet_v2.py`, results in [`backtest/results/testnet_v2.md`](backtest/results/testnet_v2.md)), scoring four miners with the validator's own engine over 11 weekly windows:

| Registry | Event rate | Reference miner | Persistence | Lag copier | Lazy |
|---|---|---|---|---|---|
| v1 rule (12 h, top 5 by pool × 8) | 2.2% | −0.170 ± 0.328 | −0.062 | −0.243 | −1.000 |
| **v2 (24 h, churn: 10 of top 20 × 8)** | **22.3%** (17.9–30.1% by week) | **+0.349 ± 0.076** (worst week +0.274) | −0.430 | −0.257 | −1.000 |

Skill is against the engine's chosen baseline, which was B2 (the lagged median of the three forecasting miners) in every v2 week, which is why copying B1 now scores below zero. A fresh v2 store has to record a day of history plus one 1-day horizon before B1 exists for the new subnets, so v2's first scores appear about two days after its genesis.

Deployed with `scripts/testnet_deploy.py` (`deploy`, `redeploy`, `start`, `status`, `stop`). To run your own miner on it, follow [docs/MINING.md](docs/MINING.md). The scores table and on-chain weights are added here as rounds resolve.

## Repo map

```
src/forecast/
  codec.py        v1 binary payload, the hotkey binding tag, parse rules
  drand.py        drand quicknet round arithmetic and timelock sealing
  admission.py    cutoff checks S1 to S6, decryption, V1 and V2
  targets/        target families as plugins: prune, burn_avg, pay_per_seat
  engine.py       losses, baselines B1 and B2, skill, gate, pooling, softmax
  scoring.py      pinball, Brier, ratio-of-sums skill, standard error
  registry.py     versioned, hashed target registry
  rounds.py       round schedule C_r = G + r x DELTA
  miner.py        per-round forecast, seal, commit
  validator.py    snapshot, open, resolve, score, set weights
  strategies.py   persistence, trend and lag-copy miners
  replay.py       mainnet panels replayed onto a host chain's blocks (localnet source)
  prune_model.py  prune-risk features and a pure-Python logistic regression
  host.py         Commitments, Uids and Owner reads; set_commitment; SetWeights
  source.py       mainnet reads with an SQLite cache and archive backoff
  snapshots.py    source snapshots from a lite node: validator resolution, miner features
  recompute.py    rebuild a round's score table from host data and a snapshot set
  board.py        the public board: consensus odds, leaderboard, hashes, reliability
  store.py        validator SQLite cache, pinned to one registry hash
  sim/            fake chain, fake drand, worlds and attacker actors
neurons/          miner.py and validator.py entry points
scripts/          simulate.py, localnet_e2e.py, recompute_round.py, board.py, manipulation_cost.py, manipulation_gain.py, forcer.py
registry/         v1.json (production), testnet.json and localnet.json
tests/            378 unit, property and simulation tests, plus 4 live chain tests
backtest/         data fetch, panels, models, REPORT.md and results/
docs/             MECHANISM.md, TESTNET.md, PITCH.md, SUBMISSION.md, JUDGING.md
```

## Status and what is next

Working today, all written in this repo during the hackathon: the miner and validator entry points, timelock sealing, admission checks, the three target plugins, the scoring engine, weights with the owner burn, the simulator and the backtest. The registries follow the backtest (prune first, BETA 15, a 7-day window). 418 tests pass, and ruff and strict pyright are clean.

Not done yet, stated plainly:

- **Testnet netuid**, live evidence and the demo video.
- **A fresh miner is weaker for its first day and a half.** Miners and validators run on a lite node and their own snapshots, so the public archive's `budget_exhausted` limit no longer stops either; until a miner's snapshots hold a day, its history features are neutral (seeding from a validator's store skips most of that).
- **Forced prunes on mainnet.** Admission prices them out, but at today's 0.0005 TAO burns that leaves few prune instances once a host pays real emission: about a quarter (1 day) and a sixth (7 days) at 1 TAO/day, almost none at the median subnet (MECHANISM.md 5.9). It is a frontier with a plan: the mainnet registry starts at 1 TAO a day, admission tightens as host emission grows, and `backtest/admission.py` re-measures coverage from the burn data in `backtest/data`.
- **Coverage.** Each prune slot is one UID. The shipped registries draw at most 160 probability slots and 8 quantile slots a round (a 495-byte payload in one 960-byte field), so prune instances are the UIDs nearest the prune line on the largest full subnets, not every UID on the network. Covering more means a larger field budget or splitting the payload across the 3 commitment fields the chain allows.
- **A stronger reference miner.** The shipped model is a logistic regression on 12 features, the light version of the backtest's gradient boosting. It earns +0.22 in the replay; the backtest's gradient boosting suggests a dedicated miner can do much better.
- **Planned, not built.** Preflight's next-epoch projection inside the baseline (MECHANISM.md 4.2); the `probation_1d` burn-in family (MECHANISM.md 2.2).
- **The 7-day backtest** now covers eight weekly walk-forward windows on 90 days of one season. Week-to-week skill moves by about ±0.05 on all UIDs and ±0.2 on the deployed instances, and a regime change (a burn spike, a dTAO rule change) is not yet in the data.

## Roadmap to mainnet

| When | Milestone |
|---|---|
| By 10 Jan 2027 | Testnet subnet live with 2 validators and 3 miners; demo video; hackathon submission |
| Jan to Feb 2027 | Public testnet season: invite Preflight users and the existing integrator; weekly skill leaderboard; tune BETA and the families on live rounds; revalidate the 7-day result on a longer window |
| Mar 2027 | Mainnet registration (τ258.23 on 15 Dec 2026); owner validator plus at least 2 external validators |
| Q2 2027 | Forecasts inside Preflight's site, API, MCP server and Telegram bot; prune-risk alerts as the first paid feature |

## Disclosure

**Pre-existing project.** Adwait Keshari also built **Preflight** ([site](https://preflight-lemon.vercel.app), [repo](https://github.com/Adwaitbytes/preflight)), a read-only Bittensor debugger: a CLI, site, `/v1` API, MCP server for Claude and Telegram bot that explain why a miner earns nothing, predict the next epoch and decode failed transactions. Preflight was built at the Bittensor Builders House in October 2026 and won its Best Developer track. Its last commit is dated 24 November 2026, before this hackathon started on 27 November.

**Prune Radar (hackathon-period work in Preflight).** Prune Radar ([/radar](https://preflight-lemon.vercel.app/radar), `/v1/forecast/prune/{network}/{netuid}`, Telegram `/risk`, MCP `prune_risk`, Doctor's prune-risk block and 50% watch alerts) was added to Preflight on 15 December 2026, commit `3caa06a`, during this hackathon. It is the subnet's first consumer, not part of the code submitted here; it runs a reference model until the subnet's consensus replaces it.

**Name clash.** An unrelated hackathon project, [btpreflight](https://github.com/sunyeung222/btpreflight) (created 9 December 2026, Developer Tools track), is a preflight-check CLI for subnet operators with a similar name. It is not ours, and neither Preflight nor Preflight Forecast uses or derives from it.

**What is new and submitted for judging.** Everything in this repository. Its first commit is dated 15 December 2026. The mechanism and its specification, the timelock sealing and payload codec, the admission checks, target families, scoring engine, miner, validator, simulator, backtest and testnet runbook were all written here. No code in `src/`, `neurons/`, `scripts/` or `tests/` imports Preflight.

**What is reused, and how.**

- **Distribution.** Preflight's existing site, API, MCP server and Telegram bot are the planned channel for selling forecasts, and its integration traffic is the evidence of demand. Those channels are not part of the code submitted here.
- **Tooling.** The backtest scripts were run from Preflight's Python environment because it already had pandas and scikit-learn installed. They import nothing from Preflight.
- **Ideas.** The mechanism spec refers to Preflight's next-epoch projection as the kind of computable quantity that belongs in the free baseline, not in what miners are paid for. Using it in the baseline is planned; no code here calls it.

## Licence

MIT. See [LICENSE](LICENSE). Copyright 2026 Adwait Keshari.
