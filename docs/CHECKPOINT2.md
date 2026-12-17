# HackQuest Checkpoint #2: Working Prototype

Ready-to-paste text for the 2026 Bittensor Global Hackathon, Track 1 (Build a Subnet). Builder: Adwait Keshari (adwaitkeshari288@gmail.com, GitHub [Adwaitbytes](https://github.com/Adwaitbytes)). Replace the **TODO** before pasting.

## Links

| | |
|---|---|
| Repository | https://github.com/Adwaitbytes/preflight-forecast |
| Testnet subnet | **netuid 726**, Bittensor testnet |
| Live forecast board | https://adwaitbytes.github.io/preflight-forecast/board/ |
| Prune Radar (the commodity, in users' hands) | https://preflight-lemon.vercel.app/radar |
| Demo video | **TODO: demo video link** |
| Run a miner | https://github.com/Adwaitbytes/preflight-forecast/blob/main/docs/MINING.md |

## Short version (one paragraph)

Preflight Forecast is a Bittensor subnet where miners forecast which UIDs get pruned next, and the chain itself is the judge. It is live on testnet as netuid 726 with a validator and four miners running and timelock-sealed forecasts already committed on chain. On 41 days of mainnet, a good model beats the chain's own pruning rule by a wide margin (7-day Brier skill +0.41 against +0.16), the end-to-end simulator pays the honest model all the weight while every copier, sybil and lazy miner ends at zero, and two validators on a local subtensor produced identical score hashes for all 32 rounds.

## Short version (two paragraphs)

Preflight Forecast is a Bittensor subnet that pays miners for calibrated odds that a UID loses its seat within 1 or 7 days, plus a low-weight forecast of each subnet's registration burn. Miners seal forecasts with drand timelock encryption inside on-chain commitments, so there is no axon and nothing to copy or withhold. Validators read the outcome from chain state they recorded from a lite node and pay only for skill above two free baselines. It is live on testnet as netuid 726, and the same forecasts already reach users through Prune Radar in Preflight.

What is proven: a 41-day mainnet backtest (7-day Brier skill +0.41, AUC 0.917), a simulator that runs the real miner and validator code on replayed mainnet and pays the reference model all the weight while six kinds of attacker end at weight 0, a full localnet run where two validators with separate stores matched all 32 score hashes, and an admission rule that makes a forced prune cost at least 3 times what it can earn. 418 tests pass, with ruff and strict pyright clean.

## What works now

- **Testnet netuid 726, live since block 8,665,276 (15 December 2026).** The owner hotkey committed the registry's SHA-256 (`fc7bc8cf...c3fce8`, the file [`registry/testnet_726.json`](../registry/testnet_726.json)) on chain; round genesis is block 8,669,099. UID 1 is the validator; UIDs 2 to 5 are the reference-model miner, a persistence (baseline) miner, a lag copier and a lazy miner, each on its own coldkey. Rounds are 300 blocks (about an hour) with a 12-hour horizon so scores resolve within a day. Source: README "Testnet deployment".
- **Registry v2 on netuid 726 since 17 December 2026, after an honest failure.** v1's 12-hour prunes on the 5 richest subnets drew 280 resolved instances and none was pruned, so the baseline (about 0.01) was unbeatable and honest skill was exactly 0: persistence and the lazy miner sat at 0, the lag copier at −0.67, the owner burned the emission. v2 (`registry/testnet_726_v2.json`, SHA-256 `89f530dd...d78eb9`, genesis block 8,680,918) asks about 1-day prunes on the 10 subnets with the most registrations over the last day, among the 20 full subnets with the most pool TAO. Before going live it was replayed on 90 days of mainnet with the miners' and validator's own code: 22.3% event rate, reference miner +0.349 ± 0.076 weekly skill (worst week +0.274), persistence −0.430, lag copier −0.257, lazy −1.000 ([backtest/results/testnet_v2.md](../backtest/results/testnet_v2.md)). Its first scores appear about two days after genesis, once a day of history and one horizon are recorded.
- **Miners commit on testnet.** A miner log reads `committed round 15 at head 8673449: Success`. Each commitment stays sealed until one round after the cutoff.
- **Miner and validator** (`neurons/miner.py`, `neurons/validator.py`) on the bittensor 11.3 SDK. No axon. Both run on a lite node and record the mainnet state they need into their own store, so neither needs an archive. Both have `--dry-run`.
- **The full mechanism**: drand timelock sealing with a hotkey binding tag, admission checks S1 to S6, three target families as plugins (7-day and 1-day prune risk, burn quantiles), ratio-of-sums Brier and pinball skill against the stronger of two free baselines, burn-in, coverage floor, significance gate, same-coldkey and near-duplicate pooling, softmax weights with commit-reveal, and the owner burning emission when nobody beats the baseline. Spec: [docs/MECHANISM.md](MECHANISM.md).
- **Public board** built by `scripts/board.py`: consensus prune odds, the skill leaderboard, per-round score hashes and a reliability chart. Today it shows the localnet run.
- **Prune Radar**, added to the pre-existing Preflight project on 15 December 2026 (commit `3caa06a`), serves per-UID prune risk on the site, API, Telegram `/risk`, MCP `prune_risk`, Doctor reports and 50% watch alerts. It runs a reference model (held out: 7-day Brier skill +0.435, AUC 0.926; 1-day +0.301, AUC 0.939) until the subnet's consensus replaces it. It is disclosed as a consumer, not submitted code.
- **An outside person can mine** with the 15-minute guide in [docs/MINING.md](MINING.md).

## What was proven

- **Prune risk is forecastable, and models differ a lot.** 41.25 days of mainnet (166 snapshots, 138 subnets, 5.3 million UID rows, last 14 days held out). 7-day Brier skill: chain rule 0.161, logistic regression 0.308, gradient boosting 0.414 [0.396, 0.433] with AUC 0.917. 1-day gradient boosting: 0.342 [0.316, 0.366], AUC 0.947. 15.3% of UIDs changed hands within a 7-day window. Source: [backtest/REPORT.md](../backtest/REPORT.md).
- **The incentives pay the right miner.** `scripts/simulate.py` runs the real miner and validator code on the 41 days of replayed mainnet. The reference model scores +0.22 (+0.37 on 7-day prune risk) and takes all the weight. Persistence, the lag copier, three same-coldkey sybils, the lazy miner, the ciphertext replayer and the late submitter all score below zero and end at weight 0. A second validator replaying from an empty store reaches the same score table bit for bit. Source: README "End-to-end simulation".
- **Two validators agree on a real chain.** `scripts/localnet_e2e.py --validators 2 --lite` on a local subtensor: two validators with separate stores scored 32 rounds with identical hashes, both committed the same round-32 hash on chain, and the honest model ended with incentive 1.0 while persistence, the copier, the lazy miner and the replayer ended with 0. Source: [docs/LOCALNET_RUN.md](LOCALNET_RUN.md).
- **Forcing a prune does not pay.** An instance is admitted only if forcing it costs at least 3 times its marginal gain, a bound checked against the scoring engine (measured gain 41% to 79% of it). With admission on, a simulated rational forcer paid 3.30 TAO in burns and earned nothing extra. The honest cost is coverage: at 1 TAO a day of host miner emission about a quarter of 1-day and a sixth of 7-day prune instances are admitted, and almost none at the median subnet's 11.26 TAO a day. Sources: `scripts/manipulation_cost.py`, `scripts/manipulation_gain.py`, `scripts/forcer.py`, [MECHANISM.md](MECHANISM.md) 5.9.
- **Engineering.** 418 tests, including property tests, pass; ruff and strict pyright are clean; CI runs all three on every push.

## What is next before the 12 January final

- **Testnet scores and weights.** Let rounds resolve on netuid 726, then publish the skill table, on-chain weights and validator score hashes in the README, and rebuild the public board from the testnet validator's store.
- **A second validator on testnet**, to show two validators committing the same score hash on a public chain, as they already do on localnet.
- **Outside miners.** Invite people to mine with [docs/MINING.md](MINING.md), so the leaderboard is not only our own neurons.
- **Demo video** and the final submission text ([docs/SUBMISSION.md](SUBMISSION.md)), targeted for 10 January 2027.
- **Stated limits we keep visible:** the 7-day backtest rests on about one to two independent test weeks and needs a longer window; a fresh miner is weaker for its first day and a half while it records history; Preflight's next-epoch projection in the baseline and a `probation_1d` family are planned, not built.
