# HackQuest submission text

Ready to paste into the 2026 Bittensor Global Hackathon form. Fill in the placeholder marked **TODO** before submitting (target: 10 January 2027; deadline 12 January 2027, 23:59 UTC+8).

## Project name

Preflight Forecast

## Builder

Adwait Keshari, adwaitkeshari288@gmail.com, GitHub [Adwaitbytes](https://github.com/Adwaitbytes)

## Track

Track 1: Build a Subnet

## One-liner

A subnet where miners forecast which Bittensor UIDs get pruned next, scored against the chain.

## Short description

Preflight Forecast is a Bittensor subnet where miners forecast 1-day and 7-day prune risk for the UIDs nearest the prune line on the largest mainnet subnets, plus 1-day registration burn quantiles at low weight. Forecasts are sealed with drand timelock encryption inside on-chain commitments, so there is no axon and no one can copy or withhold. Validators read the truth from the chain once the horizon passes and pay only for skill above free public baselines. Over eight weekly walk-forward windows on 90 days of mainnet, 7-day prune forecasts reach Brier skill +0.44 on average (every week between +0.37 and +0.50) and AUC 0.90, against 0.17 for the chain's own rule, so better models clearly earn more.

## Long description

**Problem.** Once its immunity ends, any UID on a full subnet can be replaced by a new registration. Over 41 days of mainnet, 15.3% of UIDs changed hands within a 7-day window. Each one is a lost burn and lost earnings. Explorers show the pruning rank, but no public tool scored prune probabilities against what happened. Miners, stakers, validators, incubators and funds all make decisions on that question.

**What miners do.** Each round, the instances to forecast are fixed from chain state: on the 10 full subnets with the most pool TAO, the 8 UIDs a new registration would replace first, for both prune horizons (at most 160 probabilities), plus 8 subnets' burn. A miner builds a compact binary payload of probabilities and quantiles, binds it to its hotkey, the netuid, the round and the registry hash, seals it with drand timelock encryption and submits one `set_commitment`. No axon, no open ports.

**What validators do.** At the cutoff block they snapshot all commitments and admit only valid ones (registered, inside the window, size-capped, sealed past the embargo, not a replayed ciphertext). When drand publishes the round they decrypt locally, so no reveal can be withheld. After the horizon they read the outcome from mainnet state they recorded themselves from a lite node (no archive) and score each family with ratio-of-sums skill (Brier for probabilities, pinball for quantiles) against the stronger of two free baselines: persistence or the trailing prune rate, and the lagged median of last round's forecasts. The lagged median is still sealed when a round closes, so it cannot be copied, and copying the other baseline scores about zero or below. A burn-in, a coverage floor and a significance gate decide who is eligible; same-coldkey and near-duplicate miners are pooled; weights are a softmax over skill with BETA 15 over a 7-day window and are set with commit-reveal. If nobody beats the baseline, the owner burns the emission. All sums run in a fixed order, so two validators produce the same score table bit for bit; each commits every round's hash on chain, and `scripts/recompute_round.py` rebuilds it from chain data plus the snapshot set.

**What is new, and what is not.** Prune ranks and flags are already public (Taostats, TAO.app, subnet-doctor), and drand timelock sealing is already used by subnets 6, 123 and 89. New here: scored probabilistic prune odds, the chain as the judge, pay only for skill over two free baselines, and burn quantiles.

**Evidence.**
- Backtest on 90 days of mainnet (361 six-hourly snapshots, 138 subnets, 11.1 million UID rows), walk-forward over eight non-overlapping weekly test windows with every model refitted only on outcomes known before its window: 7-day prune Brier skill +0.44 ± 0.045 (range +0.37 to +0.50), AUC 0.90; 1-day +0.39 ± 0.033, AUC 0.94. The chain's own rule gets 0.17 at 7 days and logistic regression 0.37, in every week below gradient boosting, which is the room miners compete in. The miners' deployed light model, replayed with its own code on the subnet's instances, beats the validators' baseline in all eight weeks (7-day +0.48 ± 0.21).
- An end-to-end simulator runs the real miner and validator code on 41 days of replayed mainnet state with the reference prune-risk model, a lag copier, a ciphertext replayer, three same-coldkey sybils, a lazy miner, a baseline submitter and a late submitter. The model scores +0.22 (+0.37 on 7-day prune risk) and takes all the weight; every other miner scores below zero and ends at weight 0; a second validator replaying from an empty store reaches the same table.
- 397 tests pass; ruff and strict pyright are clean.

**Go-to-market.** The commodity already ships: Prune Radar, added to Preflight on 15 December 2026 (commit `3caa06a`), serves per-UID prune risk on the site, API, Telegram `/risk`, MCP `prune_risk`, Doctor reports and 50% watch alerts, from a reference model (held out: 7-day Brier skill +0.435, AUC 0.926; 1-day +0.301, AUC 0.939). When the subnet is live, the miners' consensus replaces that model. Preflight is an existing Bittensor debugger with a site, API, MCP server and Telegram bot. One outside integration has called its "should I mine this subnet?" endpoint about 2,000 times since 9 November 2026. Planned tiers: free (delayed top-10 forecasts and the leaderboard), Pro at $29 a month with Telegram prune-risk alerts, and a $299+ a month API and data feed for funds and incubators. Half of revenue buys and burns the subnet's alpha.

**Honest limits.** The 7-day backtest covers eight weekly walk-forward windows on 90 days of one season; skill moves by about ±0.05 week to week on all UIDs and by ±0.2 for the light deployed model on its 80 instances a day. The validator needs only a lite node, but the reference miner still reads history from the public archive, which refused reads once (`budget_exhausted`). On mainnet a forced prune costs 0.0005 TAO on most large subnets, so an instance is admitted only if forcing it costs at least 3 times its marginal gain (checked against the scoring engine); a simulated forcer then loses money, but coverage shrinks with host emission: about a quarter of 1-day and a sixth of 7-day instances at 1 TAO a day, almost none at the median subnet's 11.26 TAO a day (MECHANISM.md 5.9). It is a frontier with a plan: the mainnet registry starts at 1 TAO a day, admission tightens as host emission grows, and `backtest/admission.py` re-measures coverage from the burn data in `backtest/data`. Prune instances cover the UIDs nearest the prune line on the 10 largest full subnets, not every UID. Two pieces of the spec are planned, not built: Preflight's next-epoch projection inside the baseline, and a `probation_1d` burn-in family. Testnet emission has no value, so the hackathon shows the mechanism works, not that incentives hold at mainnet scale.

## Disclosure statement

This submission builds on a pre-existing project by the same builder. Preflight (https://preflight-lemon.vercel.app, https://github.com/Adwaitbytes/preflight) is a read-only Bittensor debugger (CLI, site, API, MCP server, Telegram bot) built at the Bittensor Builders House in October 2026, where it won the Best Developer track. Its last pre-hackathon commit is dated 24 November 2026, before this hackathon began on 27 November 2026, and it is not submitted for judging. During the hackathon, on 15 December 2026 (commit `3caa06a`), Prune Radar was added to Preflight as this subnet's first consumer; it is not part of this submission's code.

Name clash: an unrelated hackathon project called btpreflight (github.com/sunyeung222/btpreflight, created 9 December 2026, Developer Tools track) has a similar name. It is not ours, and we do not use it.

Preflight Forecast is a new project in a new repository whose first commit is dated 15 December 2026. Everything in it is new work for this hackathon: the incentive mechanism and its specification, timelock sealing and the payload codec, admission checks, target families, the scoring engine, the miner, the validator, the simulator, the mainnet backtest and the testnet runbook. Its code does not import Preflight. What is reused from Preflight is distribution (its site, API, MCP server and Telegram bot are the planned sales channel, and its integration traffic is our evidence of demand) and its Python environment, which ran the backtest scripts.

## Links

| | |
|---|---|
| Repository | https://github.com/Adwaitbytes/preflight-forecast |
| Demo video | **TODO: Forecast demo video link** |
| Testnet netuid | **726** |
| Pitch and GTM | https://github.com/Adwaitbytes/preflight-forecast/blob/main/docs/PITCH.md |
| Mechanism spec | https://github.com/Adwaitbytes/preflight-forecast/blob/main/docs/MECHANISM.md |
| Backtest report | https://github.com/Adwaitbytes/preflight-forecast/blob/main/backtest/REPORT.md |
| Pre-existing project (disclosed) | https://preflight-lemon.vercel.app |
| Preflight product video (pre-existing project) | https://drive.google.com/file/d/1h2e8JKmDZNxMYGIeYhRd8QaqjNFUZslB/view?usp=sharing |

**TODO before submitting:** add the final video link.

## Tech stack

- Python 3.13, managed with uv
- bittensor SDK 11.3: Commitments pallet (`set_commitment`), `bittensor.timelock` (drand quicknet), `SetWeights` with commit-reveal
- pydantic for typed protocol models and the registry
- SQLite for the validator store and the source-read cache
- pytest and hypothesis (property tests), ruff, pyright in strict mode
- Backtest: pandas, NumPy, scikit-learn (gradient boosting, logistic regression), pyarrow

## What was built during the hackathon

The hackathon started on 27 November 2026. This repository's first commit is dated 15 December 2026, and every commit below is from that date.

**Foundation**
- Project scaffold: Python 3.13, uv, bittensor 11.3, strict pyright, ruff, pytest with live chain tests behind a marker
- Typed protocol models for targets, rounds, forecasts, commitments and resolutions
- Scoring primitives: pinball loss, CRPS from quantiles, Brier and log score, skill against a baseline, burn-in, softmax weights; property tests showing the scores are proper and that copying the baseline earns nothing
- Read-only chain readers pinned to explicit blocks: burn, incentive, emission, hotkey on a UID, pruned between two blocks

**Sealing and payloads**
- Payload codec v1: fixed little-endian layout with an 8-byte tag binding hotkey, netuid, round and registry hash
- A pure-Python SS58 codec, so binding never imports bittensor
- drand timelock sealing: round arithmetic, the 960-byte commitment field, and the envelope a validator rebuilds and decrypts itself

**Mechanism**
- Round schedule and a versioned, hashed target registry (testnet and production)
- Target families as plugins: prune, burn day-average and pay per seat (disabled), each with instances, ground truth, baseline, manipulation bound and insider tripwire
- Registries that follow the backtest: 7-day prune risk 0.6, 1-day prune risk 0.3, 1-day burn 0.1, BETA 15, a 7-day window
- Admission checks S1 to S6 on the cutoff snapshot, then local decryption with round and binding checks
- Scoring engine: lagged-ensemble baseline B2, ratio-of-sums skill, standard error, burn-in, coverage, same-coldkey and near-duplicate pooling, softmax weights, owner burn when nobody is eligible; fixed-order sums for bit-identical tables

**Miner and validator**
- Miner strategies: persistence (the baseline), trend (a logistic prune-risk model on 12 chain features, and an AR(1) for burn that falls back to the baseline) and lag-copy (a deliberate copier for the demo)
- Validator store in SQLite, pinned to one registry hash and netuid
- Host chain layer: commitments, UIDs and owners at a block; hotkey-signed `set_commitment`; `SetWeights` under commit-reveal
- Source reader with an on-disk cache and backoff for the metered public archive
- Miner: one sealed commitment per round inside the lead window, with quota and timing guards, and a dry run
- Validator: files rounds at the cutoff, opens payloads after drand, resolves truth after finality, scores, sets versioned weights and commits the score-table hash; a fresh validator reaches the same table as a long-running one
- Entry points `neurons/miner.py` and `neurons/validator.py` with `--dry-run` and a registry-hash check

**Evidence**
- End-to-end simulator with real miners and validator against a fake chain and drand on replayed mainnet snapshots, with the reference model and six kinds of attacker
- Mainnet backtest: 90 days with an eight-week walk-forward for prune risk (41.25-day single split for the other targets), 138 subnets, prune risk, burn, pay per seat, incentive and prices, with bootstrap intervals and a BETA recommendation
- Mechanism specification (`docs/MECHANISM.md`) and testnet runbook (`docs/TESTNET.md`)
- 378 passing tests
