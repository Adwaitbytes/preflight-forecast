# Where each judging criterion is evidenced

A map for judges, from each criterion to the files that back it. Only work in this repository is submitted; see the Disclosure section of the [README](../README.md#disclosure).

| Criterion | Weight | Where to look | What it shows |
|---|---|---|---|
| Incentive mechanism | 30% | [MECHANISM.md](MECHANISM.md) sections 3 to 5; [`src/forecast/engine.py`](../src/forecast/engine.py), [`admission.py`](../src/forecast/admission.py), [`scoring.py`](../src/forecast/scoring.py); [`scripts/simulate.py`](../scripts/simulate.py) | Proper scores (Brier, pinball) as ratio-of-sums skill against the stronger of two free baselines; registries set by the backtest (prune 7-day 0.6, 1-day 0.3, burn 0.1, BETA 15, 7-day window); timelock sealing with a hotkey binding tag; burn-in, coverage floor and significance gate; same-coldkey and near-duplicate pooling; softmax weights with the owner burning when nobody is eligible; a manipulation bound per instance. On 41 days of replayed mainnet the simulator's reference model scores +0.22 and takes all the weight, while every attacker (lag copier, ciphertext replayer, sybils, baseline submitter, lazy and late miners) scores below zero and ends at weight 0 (README "End-to-end simulation"). MECHANISM.md marks what is planned, not built. |
| Technical execution | 25% | [`src/forecast/`](../src/forecast), [`neurons/`](../neurons), [`tests/`](../tests); README Quick start | A working miner and validator on the bittensor 11.3 SDK, no axon. 354 tests, including property tests, pass; ruff and strict pyright are clean. Two validators produce bit-identical score tables (the simulator checks this on every run). Dry runs for both neurons; no live dry run has completed yet, because the public archive refused the historical reads (README "Status"). |
| Market relevance | 15% | README "The problem" and "The commodity"; [PITCH.md](PITCH.md) | 15.3% of mainnet UIDs changed hands within a 7-day window ([backtest/REPORT.md](../backtest/REPORT.md)). Named customer segments. One outside integration has called Preflight's "should I mine this subnet?" endpoint about 2,000 times since 9 November 2026 ([MECHANISM.md](MECHANISM.md) 8.2). |
| Suitability for Bittensor | 10% | README "Why Bittensor"; [backtest/REPORT.md](../backtest/REPORT.md) answer (c); [backtest/results/prune.md](../backtest/results/prune.md) | Truth is public chain state, so validators need no trust. The model spread at 7 days (chain rule 0.16, logistic 0.31, gradient boosting 0.41 Brier skill) is the room for competing miners. Uses Bittensor primitives directly: Commitments, drand timelock, commit-reveal weights. |
| Scalability and sustainability | 10% | [MECHANISM.md](MECHANISM.md) sections 2.2, 3.4, 6 and 8.4 to 8.5; [`registry/`](../registry); [`src/forecast/targets/`](../src/forecast/targets) | One commitment per miner per round and one weight transaction per tempo per validator. Target families are plugins behind a versioned, hashed registry, so families change without code changes. Today one 960-byte field carries up to 160 prune probabilities (the UIDs nearest the prune line on the 10 largest full subnets) and 8 burn forecasts, in 495 bytes; 3 fields are allowed. Validator state rebuilds from the chain. Revenue beyond emissions buys and burns alpha. |
| Go-to-market | 10% | [PITCH.md](PITCH.md); [MECHANISM.md](MECHANISM.md) section 8 | Distribution through Preflight's existing site, API, MCP server and Telegram bot; paid tiers (hypotheses); a fund and incubator data feed; a dated roadmap to mainnet; the Bitstarter ask. |

## Required deliverables

| Deliverable | Where |
|---|---|
| Project overview and track | [README](../README.md), [SUBMISSION.md](SUBMISSION.md) |
| Open-source repo, setup instructions, technical docs | This repo (MIT); README Quick start; [MECHANISM.md](MECHANISM.md); [TESTNET.md](TESTNET.md) |
| Working prototype | `neurons/miner.py`, `neurons/validator.py`, `scripts/simulate.py` |
| Demo video | Placeholder in the README; to be recorded |
| Testnet deployment with netuid | README "Testnet deployment": **NETUID TBD** |
| Short pitch or written GTM summary | [PITCH.md](PITCH.md) |
