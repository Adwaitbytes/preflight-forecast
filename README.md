# Preflight Forecast

**A Bittensor subnet that pays miners to forecast which UIDs get pruned next, scored against the chain itself.**

Track 1, Build a Subnet. 2026 Bittensor Global Hackathon. Built by Adwait Keshari ([@Adwaitbytes](https://github.com/Adwaitbytes)).

| | |
|---|---|
| Testnet deployment | **NETUID: TBD** (runbook: [docs/TESTNET.md](docs/TESTNET.md)) |
| Demo video | **Coming soon.** A Forecast demo will be linked here. Until then, the [Preflight product video](https://drive.google.com/file/d/1h2e8JKmDZNxMYGIeYhRd8QaqjNFUZslB/view?usp=sharing) shows the existing tool this subnet plugs into. |
| Mechanism spec | [docs/MECHANISM.md](docs/MECHANISM.md) |
| Backtest | [backtest/REPORT.md](backtest/REPORT.md) |
| Pitch and go-to-market | [docs/PITCH.md](docs/PITCH.md) |
| Where each judging criterion is evidenced | [docs/JUDGING.md](docs/JUDGING.md) |
| Pre-existing work | See [Disclosure](#disclosure). Only this repo is submitted as new work. |

---

## The problem

Every UID on Bittensor can be replaced by a new registration once its immunity ends. On a full subnet the chain replaces the non-immune UID with the lowest emission. Over the 41 days of mainnet in our backtest, **15.3% of UIDs changed hands within a 7-day window** and 3.4% within a single day ([backtest/REPORT.md](backtest/REPORT.md), prune table).

Losing a UID means losing the registration burn and the seat's future earnings. Nobody publishes a calibrated answer to "how likely is this UID to be gone next week?". People guess from the metagraph.

## The commodity: prune-risk forecasts

A probability, per UID, that the hotkey holding it loses it within 1 day or 7 days, plus a low-weight 1-day quantile forecast of each subnet's registration burn. Who pays for that:

| Customer | Question they ask | Why a forecast is worth money |
|---|---|---|
| Miners and mining operators | Is my UID about to be pruned? Is this subnet worth a registration? | Avoids burns on seats that will not last; times registrations and deregistrations |
| Stakers | Which subnets are churning their miners? | Churn is a leading signal of subnet health |
| Validators | Where are seats turning over? | Planning where to run and which miners to expect |
| Incubators and funds | Which subnets keep their miners? | Due diligence across 128+ subnets in one feed |

Demand is already visible: one outside integration has called Preflight's "should I mine this subnet?" endpoint about 2,000 times since 9 November 2026 ([docs/MECHANISM.md](docs/MECHANISM.md), section 8.2).

## Why Bittensor

Prune risk is a problem where better models win by a wide margin, and where no single model is the last word. On 41 days of mainnet the spread between ordinary models is large ([backtest/REPORT.md](backtest/REPORT.md)):

| 7-day prune risk | Brier skill vs base rate | AUC |
|---|---|---|
| The chain's own pruning rule | 0.161 | 0.754 |
| Logistic regression | 0.308 | 0.879 |
| Gradient boosting | **0.414** [0.396, 0.433] | **0.917** |

Those are off-the-shelf models with about 22 features. The gap from the rule to gradient boosting is the room miners compete in, and the best miners will add signals we did not use. A subnet turns that into a running competition with a public, verifiable score, instead of one team's model that stops improving.

Validators need no trust and no private data: the truth is public chain state, read from an archive node once the horizon passes.

## How it works

Miners never serve an axon and validators never query one. Every forecast goes through the chain, sealed with drand timelock encryption inside an on-chain commitment.

```mermaid
flowchart LR
    A["Round opens: instance set fixed at block O_r"] --> B["Miner forecasts and seals with drand timelock"]
    B --> C["set_commitment on the subnet"]
    C --> D["Cutoff C_r: validator snapshots all commitments"]
    D --> E["drand round published: validator decrypts locally"]
    E --> F["Horizon passes: truth read from mainnet archive"]
    F --> G["Score: Brier and pinball skill vs free baselines"]
    G --> H["Gate, pool duplicates, softmax"]
    H --> I["SetWeights with commit-reveal"]
```

1. **Commit.** At the start of round `r`, the instances to forecast are fixed from chain state, so every miner knows the question. A miner builds a compact binary payload (MECHANISM.md 3.4), binds it to its hotkey, the netuid, the round and the registry hash, seals it with `bittensor.timelock` and submits one `Commitments.set_commitment`.
2. **Cutoff.** At block `C_r` the validator snapshots `CommitmentOf` and admits only commitments that pass checks S1 to S6 (registered, inside the window, one field of at most 960 bytes, opening inside the embargo, no replayed ciphertext).
3. **Reveal.** Once drand publishes the round, every validator rebuilds the envelope from chain fields and decrypts it locally. No miner has to reveal anything, so nobody can withhold a reveal.
4. **Resolve.** When the horizon has passed and the block is final, the validator reads the outcome from mainnet.
5. **Score.** Per family, ratio-of-sums skill against a public baseline, `1 - sum(miner loss) / sum(baseline loss)`, with Brier loss for probabilities and pinball loss for quantiles, over a 14-round window.
6. **Weights.** Miners that pass the burn-in and significance gate share weight through a softmax over skill. If nobody beats the baseline, all weight goes to the owner UID, which burns it.

## Mechanism summary

The full specification is [docs/MECHANISM.md](docs/MECHANISM.md). The short version:

- **Pay only for what the chain cannot compute yet.** Baseline B1 is persistence (quantiles) or the trailing prune rate for the instance's rank bucket (probabilities). Baseline B2 is the lagged median of last round's revealed forecasts. Each window uses whichever was stronger, so copying anything public scores about zero.
- **Proper scores.** Brier and pinball are strictly proper per instance, and the ratio-of-sums skill is a positive affine transform of each loss, so reporting your true belief is optimal.
- **Abstaining costs.** A missing slot scores twice the baseline loss, so a miner cannot cherry-pick easy instances.
- **Eligibility.** At least `N_MIN` resolution rounds, coverage of at least 0.8, and skill above `max(0.005, 1.0 x SE)`, where SE is the standard error over rounds.
- **Weights.** `w_i ∝ exp(BETA x S_i)` over eligible miners. The backtest recommends BETA = 15 on a 7-day window: a real 0.19 skill gap gives about a 17x weight ratio, while one standard deviation of noise moves weights only about 1.25x (REPORT.md, answer (d)). The committed registries still carry the pre-backtest default of 20; see [Status](#status-and-what-is-next).
- **Determinism.** Every sum runs in a fixed order through `math.fsum`, so two honest validators produce the same score table bit for bit. Each validator commits the table's SHA-256 on chain as an audit trail.

### Anti-gaming

| Attack | Defence | Evidence |
|---|---|---|
| Copying another miner in the same round | Payloads are timelocked until one round after the cutoff; S4 rejects anything readable earlier | `src/forecast/admission.py` |
| Replaying someone's ciphertext | The payload carries a tag over the original hotkey (V2), and identical bytes are voided (S6) | simulator `replayer`: skill -1.0, weight 0 |
| Copying last round's revealed forecasts | They are at least two rounds stale, and the lagged consensus is baseline B2 | simulator `lag-copier`: negative skill, weight 0 |
| Submitting the free baseline | Skill is about 0 or below, which fails the significance gate | simulator `persistence`: weight 0 |
| Sybils with spread-out variants | Burn per seat, same-coldkey and near-duplicate pooling, significance gate, many instances per window | simulator `sybil-1..3`: pooled into one component, weight 0 |
| Skipping hard instances | Abstaining scores twice the baseline loss; coverage must be at least 0.8 | simulator `lazy`: coverage 0.45, weight 0 |
| Weight copying by validators | Commit-reveal on weights; honest computation is cheap; copiers cannot change what miners earn | MECHANISM.md 5.3 |
| Forcing a prune to make a forecast true | Costs a registration burn per push; the payoff per instance is bounded by `Gain <= W x E_round x (BETA / 4) x dS_max`, instances failing `C_manip >= 3 x Gain` are dropped, and the host netuid is never a target | MECHANISM.md 5.9, `src/forecast/targets/base.py` |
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
- **Caveat, stated in the report:** the 7-day test has only 8 daily origins with overlapping windows, so its intervals are too narrow. It needs revalidating on a longer window before mainnet.

### End-to-end simulation

`scripts/simulate.py` runs the real miner and validator code against a fake host chain and drand beacon, replaying the backtest's mainnet snapshots. It includes honest miners and every attacker in the table above. Output of `uv run python scripts/simulate.py` on 15 December 2026, abridged:

```
window ending round 55; baselines burn_avg_1d=B1, pay_per_seat_3d=B2, prune_3d=B2
 uid  miner             skill      se   cov rnds pool  weight  status
   2  informed        +0.8435  0.0243  1.00   13    -  0.9322  ELIGIBLE
   3  informed-b      +0.7125  0.0775  1.00   13    -  0.0678  ELIGIBLE
   7  lag-copier      -0.1749  0.0712  0.97   13    -  0.0000  S -0.1749 <= 0.0712
   5  persistence     -0.2128  0.0310  1.00   13    -  0.0000  S -0.2128 <= 0.0310
   6  lazy            -0.2999  0.0227  0.45   13    -  0.0000  coverage 0.45; S -0.2999 <= 0.0227
  11  sybil-3         -0.3106  0.0652  1.00   13    9  0.0000  S -0.3106 <= 0.0652
  10  sybil-2         -0.3159  0.0638  1.00   13    9  0.0000  S -0.3159 <= 0.0638
   9  sybil-1         -0.3312  0.0566  1.00   13    9  0.0000  S -0.3312 <= 0.0566
   4  trend           -0.3330  0.0581  1.00   13    -  0.0000  S -0.3330 <= 0.0581
   8  replayer        -1.0000  0.0000  0.00   13    -  0.0000  coverage 0.00; S -1.0000 <= 0.0050
  12  late            -1.0000  0.0000  0.00   13    -  0.0000  coverage 0.00; S -1.0000 <= 0.0050
weights set 51 times through the host (commit-reveal on)
a second validator replaying from an empty store got the same table, bit for bit
```

The two `informed` miners stand in for real models: the simulator lets them see the outcome through noise, the way a better model sees it through better features. Every copier, sybil, replayer and lazy miner ends at weight 0, and a second validator rebuilt from an empty store reached the identical table. On this replay the simple `trend` reference miner does not beat the baseline either, which is why a stronger reference miner is on the list below.

## Quick start

Needs [uv](https://docs.astral.sh/uv/) and Python 3.13.

```sh
git clone https://github.com/Adwaitbytes/preflight-forecast
cd preflight-forecast
uv sync
```

**Checks.** 343 tests pass, and ruff and strict pyright are clean (15 December 2026).

```sh
uv run ruff check
uv run pyright
uv run pytest                 # unit, property and simulation tests; chain tests are skipped
uv run pytest -m chain        # the 4 tests that read the public archive node
```

**Simulation, no chain needed.** Each run takes under 10 seconds.

```sh
uv run python scripts/simulate.py                     # replays backtest/data/raw if present
uv run python scripts/simulate.py --synthetic         # seeded synthetic network
uv run python scripts/simulate.py --without-informed  # nobody has an edge: the owner burns the emission
```

The replayed snapshots in `backtest/data/raw/` are not in git because of their size. Without them, the simulator falls back to the synthetic world.

**Miner and validator dry runs.** Both read the live chain, print what they would send and submit nothing. No wallet is needed. Historical source reads go through the public archive, which meters them, so a first run can take several minutes; `--source-cache <file>` keeps those reads on disk.

```sh
uv run python neurons/miner.py --netuid <NETUID> --hotkey-ss58 <HOTKEY_SS58> --dry-run
uv run python neurons/validator.py --netuid <NETUID> --dry-run --once
```

Flags fall back to the environment variables `NETWORK` (host chain, default `test`), `SOURCE` (the chain being forecast, default `archive`), `NETUID`, `WALLET` and `HOTKEY`. Miner strategies: `persistence` (submits the baseline; expected weight 0), `trend` (the reference model) and `lag-copy --copy-hotkey <SS58>` (a deliberate copier for the demo).

**Testnet.** Wallets, funding, subnet creation, hyperparameters, registration, the registry-hash commitment and running miners and validators are in [docs/TESTNET.md](docs/TESTNET.md), with every `btcli` flag checked against bittensor 11.3.

## Testnet deployment

| | |
|---|---|
| Network | Bittensor testnet (`wss://test.finney.opentensor.ai:443`) |
| **NETUID** | **TBD** |
| Registry | `registry/testnet.json`, its SHA-256 committed by the owner hotkey |
| Round length | 1,800 blocks (about 6 hours) |
| Planned neurons | 2 validators, a baseline miner, a reference-model miner, a deliberate copier |

This section will list the netuid, the UIDs and the on-chain evidence (matching validator score hashes, weights) once the subnet is live.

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
  host.py         Commitments, Uids and Owner reads; set_commitment; SetWeights
  source.py       mainnet reads with an SQLite cache and archive backoff
  store.py        validator SQLite cache, pinned to one registry hash
  sim/            fake chain, fake drand, worlds and attacker actors
neurons/          miner.py and validator.py entry points
scripts/          simulate.py
registry/         v1.json (production) and testnet.json
tests/            343 unit, property and simulation tests, plus 4 live chain tests
backtest/         data fetch, panels, models, REPORT.md and results/
docs/             MECHANISM.md, TESTNET.md, PITCH.md, SUBMISSION.md, JUDGING.md
```

## Status and what is next

Working today: the full miner and validator, sealing, admission, scoring, weights, the simulator and the backtest. All of it was written in this repo during the hackathon.

Not done yet, stated plainly:

- **Registry v2, prune first.** The committed registries (`registry/v1.json`, `registry/testnet.json`) were written before the backtest finished. They weight burn 0.4, pay per seat 0.4 and prune 0.2, with BETA 20. The backtest says to make prune risk the main target at 1 and 7 days, keep 1-day burn at a low weight, drop pay per seat and use BETA 15. That is a registry change, not a code change: families are plugins, and the registry is versioned and hashed on chain.
- **Coverage.** Each prune slot is one UID. The v1 payload holds up to 150 probability slots in one field, so prune instances are the UIDs closest to the prune line on the largest full subnets, not every UID on the network. Covering more means splitting the payload across the 3 commitment fields the chain allows.
- **A stronger reference miner.** The shipped `trend` strategy is simple. A gradient-boosting miner built on the backtest features is planned.
- **Testnet netuid**, live evidence and the demo video.

## Roadmap to mainnet

| When | Milestone |
|---|---|
| By 10 Jan 2027 | Testnet subnet live with 2 validators and 3 miners; registry v2 (prune first); demo video; hackathon submission |
| Jan to Feb 2027 | Public testnet season: invite Preflight users and the existing integrator; weekly skill leaderboard; tune BETA and the families on live rounds; revalidate the 7-day result on a longer window |
| Mar 2027 | Mainnet registration (τ258.23 on 15 Dec 2026); owner validator plus at least 2 external validators |
| Q2 2027 | Forecasts inside Preflight's site, API, MCP server and Telegram bot; prune-risk alerts as the first paid feature |

## Disclosure

**Pre-existing project.** Adwait Keshari also built **Preflight** ([site](https://preflight-lemon.vercel.app), [repo](https://github.com/Adwaitbytes/preflight)), a read-only Bittensor debugger: a CLI, site, `/v1` API, MCP server for Claude and Telegram bot that explain why a miner earns nothing, predict the next epoch and decode failed transactions. Preflight was built at the Bittensor Builders House in October 2026 and won its Best Developer track. Its last commit is dated 24 November 2026, before this hackathon started on 27 November.

**What is new and submitted for judging.** Everything in this repository. Its first commit is dated 15 December 2026. The mechanism and its specification, the timelock sealing and payload codec, the admission checks, target families, scoring engine, miner, validator, simulator, backtest and testnet runbook were all written here. No code in `src/`, `neurons/`, `scripts/` or `tests/` imports Preflight.

**What is reused, and how.**

- **Distribution.** Preflight's existing site, API, MCP server and Telegram bot are the planned channel for selling forecasts, and its integration traffic is the evidence of demand. Those channels are not part of the code submitted here.
- **Tooling.** The backtest scripts were run from Preflight's Python environment because it already had pandas and scikit-learn installed. They import nothing from Preflight.
- **Ideas.** The mechanism spec refers to Preflight's next-epoch projection as the kind of computable quantity that belongs in the free baseline, not in what miners are paid for.

## Licence

MIT. See [LICENSE](LICENSE). Copyright 2026 Adwait Keshari.
