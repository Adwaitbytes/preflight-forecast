# Preflight Forecast on a local subtensor chain

Author: Adwait Keshari. Run on 15 December 2026 with `uv run python scripts/localnet_e2e.py`. The run went from a clean state to on-chain weights in **31.1 minutes** and passed: the honest model holds all the incentive, and the persistence miner, the copier, the lazy miner and the replayer hold none.

This run stands in for testnet ([TESTNET.md](TESTNET.md)). It uses the real chain (`ghcr.io/raofoundation/subtensor-localnet:devnet`, runtime `node-subtensor` spec 502), real drand quicknet timelock encryption, the real `neurons/miner.py` and `neurons/validator.py` processes, and the chain's own commit-reveal for weights. What differs from testnet is listed at the end.

## What the script does

1. **Starts the chain.** It starts a fresh container with fast blocks (measured 0.335 s per block). The RPC node is switched to `--state-pruning archive`, because the image's default 256-block pruning discards state after about 85 s, and the validator reads commitments and timestamps at past cutoffs.
2. **Creates keys.** It generates local-only keys for the owner, the validator and five miners under `.localnet/wallets/` (gitignored, no password). No mnemonic is printed. `//Alice` (devnet sudo) funds them with `force_set_balance`.
3. **Creates and configures the subnet.** The owner key creates the subnet. Sudo sets the hyperparameters from TESTNET.md section 4, with a short tempo. The owner key starts the subnet.
4. **Registers the neurons.** It registers the validator and the miners, then stakes τ1,000 on the validator and waits for its validator permit.
5. **Publishes the registry.** It rebuilds `registry/localnet.json` for this chain's genesis and measured block time, then commits the registry's SHA-256 from the owner hotkey as a plaintext `Sha256` field.
6. **Runs the neurons.** It launches the validator and four miner processes, and runs the replayer as a thread in the script.
7. **Reads back the result.** After round 5 the miners stop. The script waits until every instance has resolved and the model's on-chain incentive exceeds 0.5. It then reads the result back from the chain and the validator's store, and stops and removes the container.

| Miner | How it runs | What it does |
|---|---|---|
| model | `miner.py --strategy trend` | The honest reference model: logistic prune risk on chain features |
| persistence | `miner.py --strategy persistence` | Sends the public baseline |
| copier | `miner.py --strategy lag-copy --copy-hotkey <model>` | Copies the model's forecasts once drand has opened them |
| lazy | `miner.py --strategy lazy` | Sends today's value as every quantile and abstains on prunes |
| replayer | thread in the script | Resubmits the model's ciphertext, unchanged, from its own hotkey, before the cutoff |

## The two hard problems

### (a) drand timelock works on the localnet: no fallback was needed

- **The chain keeps current drand pulses.** At block 2, `Drand.LastStoredRound` was 0. By the end of the run it was 34,828,544. Quicknet's current round when the run started was 34,827,928, so the chain's offchain worker had been storing live pulses.
- **The miners used real quicknet encryption.** They sealed with `bittensor.timelock.encrypt` to a real quicknet round, for example round 34,828,033 for round 1. Each commitment was a 579-byte `TimelockEncrypted` field.
- **The validator opened every admitted payload.** It decrypted locally with the round signature fetched from the drand HTTP API: 20 of 20 opened with status `ok`.
- **The chain also revealed every timelocked commitment.** By itself, it filled `Commitments.RevealedCommitments` with one reveal per miner.

No hash commit-reveal fallback was used or added.

### (b) Ground truth: replayed mainnet panels

The validator does not read live finney. It replays the backtest's cached mainnet panels (`backtest/data/{subnet,uid}_panel.parquet`, 41 days on a 6-hour grid) through the new `forecast.replay.ReplaySource`, selected with `--source replay --replay-origin N`:

- **The mapping.** Host block `h` shows mainnet block `N + h`. Block numbers stay mainnet numbers, so the families, the prune model and its `BLOCKS_PER_DAY` arithmetic run unchanged.
- **Timestamps.** Each replayed block takes its host block's timestamp, so the validator's host-to-source mapping is exact.
- **Speed.** Mainnet therefore runs at about 36 times real time: a 12-hour mainnet horizon (3,600 blocks) resolves in about 20 minutes.
- **No look-ahead.** Nothing past the host's best head can be read through the view.
- **Where the run sits in the panels.** Genesis maps to 12 mainnet days into the panels, the same stretch the simulator scores: `N` = 9,512,667, genesis host block 333 = mainnet block 9,513,000.

I chose replay over live finney with short horizons for three reasons:

- The prune baseline needs days of trailing history.
- The public archive had refused our historical reads (`budget_exhausted`).
- Live 12-hour horizons would take 12 real hours.

The panel file is public, so a miner could in principle read ahead in it. That is acceptable for a mechanism test and is not the testnet setting.

## Real output

**Setup** (script log):

```
[03:55:48] chain up at block 2; Drand.LastStoredRound 0, quicknet now 34827928
[03:56:19] owner 5HboB817rd... created netuid 2
[03:56:56] registered owner uid 0, validator uid 1, model uid 2, persistence uid 3, copier uid 4, lazy uid 5, replayer uid 6
[03:57:26] hyperparameters {'tempo': 100, 'commit_reveal_weights_enabled': True, 'commit_reveal_period': 1, 'weights_version': 1, 'weights_rate_limit': 0, 'immunity_period': 5000, 'max_validators': 64, 'activity_cutoff': 1388}
[03:57:27] measured 0.335 s per block; genesis 333; DELTA 300 blocks; host block h replays mainnet block 9512667 + h; registry sha256 f0c22b70400a64faf394cfaf73fdb2f2b7afb9d5ce86884a6652960c8fdfd46c
```

**Commitments seen at each cutoff.** These are the `TimelockEncrypted` fields in `CommitmentOf`, read at the cutoff block, with the block each one landed in:

```
round 1 cutoff 633:  lazy@396;  model@403;  persistence@397;  copier@397;  replayer@405
round 2 cutoff 933:  lazy@695;  model@696;  persistence@696;  copier@695;  replayer@697
round 3 cutoff 1233: lazy@994;  model@994;  persistence@994;  copier@999;  replayer@997
round 4 cutoff 1533: lazy@1295; model@1295; persistence@1295; copier@1300; replayer@1298
round 5 cutoff 1833: lazy@1595; model@1595; persistence@1595; copier@1602; replayer@1596
```

Every round has 88 slots: 80 prune instances (8 UIDs on each of 10 subnets) and 8 burn instances. Each round's fields were 579 bytes, sealed to quicknet round 34,828,033 for round 1.

**Admission by the validator** (from its store):

| Round | model | persistence | copier | lazy | replayer |
|---|---|---|---|---|---|
| 1 to 5 | admitted, opened ok | admitted, opened ok | admitted, opened ok | admitted, opened ok | **S6: ciphertext copies an earlier commitment** |

The owner's registry hash and the validator's score hash are `Sha256` fields. Admission skips them as S2 or S3, as designed.

**Score table.** The window ends at round 17, all five committed rounds have resolved, and the baselines are `burn_avg_12h=B1` and `prune_12h=B2`:

```
 uid  miner             skill      se   cov rnds pool  weight  status
   2  model           +0.6668  0.0485  1.00    5    -  1.0000  ELIGIBLE
   3  persistence     -0.1283  0.0935  1.00    5    -  0.0000  S -0.1283 <= 0.0935
   4  copier          -0.6321  0.1747  0.56    5    -  0.0000  coverage 0.56; S -0.6321 <= 0.1747
   5  lazy            -0.9194  0.0043  0.09    5    -  0.0000  coverage 0.09; S -0.9194 <= 0.0050
   6  replayer        -1.0000  0.0000  0.00    5    -  0.0000  coverage 0.00; S -1.0000 <= 0.0050
score table sha256 e768376fab77a59638eb84961a2eca8fb645db1e78abae2abec51494b0a3ddec
```

**Weights set by the validator.** The validator calls `SetWeights` once per round, through commit-reveal:

- **Blocks 295 to 4,816: `{0: 1.0}`.** Before burn-in completes (3 resolved rounds), nobody is eligible and all weight goes to the owner, which burns it (MECHANISM.md section 4.8).
- **Block 5,117 onwards: `{2: 1.0}`.** From then on all the weight goes to the model.

After every weight set, the validator committed its score-table hash. The last one on chain is `b8593ebd471650d9…`.

**On chain at block 5,483:**

```
on-chain weights of validator uid 1: [(2, 65535)]
uid  0 owner        incentive 0.000000 emission 0.000000000β
uid  1 validator    incentive 0.000000 emission 41.000228800β
uid  2 model        incentive 1.000000 emission 41.000228800β
uid  3 persistence  incentive 0.000000 emission 0.000000000β
uid  4 copier       incentive 0.000000 emission 0.000000000β
uid  5 lazy         incentive 0.000000 emission 0.000000000β
uid  6 replayer     incentive 0.000000 emission 0.000000000β
verdict: pass (model incentive 1.0000, others max 0.0000)
container forecast_localnet stopped and removed
done in 31.1 min
```

## Two validators on a lite source (15 December 2026)

`uv run python scripts/localnet_e2e.py --validators 2 --lite --no-commit-reveal` ran the same subnet with two validator processes, each with its own key, stake and store, both reading the replayed source through `SnapshotSource` with a 200-block state window (MECHANISM.md 6.3), so neither ever read source state older than 200 blocks. It **passed** in 56.2 minutes; its report is `.localnet/report.json`.

**Why 20 rounds.** A lite validator records its own history, and prune B1 is withheld until every history origin has a recorded outcome, so nothing is scored for the history plus one horizon. With `--lite` the run registry keeps 4 rounds of history (`LITE_HISTORY_ROUNDS`) and the miners commit 20 rounds by default, so B1 exists from round 15 and rounds 15 to 20 are scored. Rounds 1 to 14 resolve but pay nobody.

**Why weights in the clear.** The first attempt (commit-reveal on, same command without the flag) stopped paying after about 15 minutes: the chain's drand worker got HTTP 429 from api.drand.sh (130,564 refusals in the container log), `Drand.LastStoredRound` stalled at 34,841,813, and the chain could not reveal any weights committed after that. Both validators had set `{3: 1.0}` five times from block 9,010, and on-chain weights stayed at the owner. The 31-minute runs above finish before the worker falls behind. `--no-commit-reveal` sets weights in the clear for this long run; commit-reveal itself is shown by the single-validator run. The validators still opened every miner payload with real quicknet timelock decryption, from the drand HTTP API.

**Real output:**

```
[16:20:57] hyperparameters {'tempo': 100, 'commit_reveal_weights_enabled': False, 'commit_reveal_period': 1, 'weights_version': 1, 'weights_rate_limit': 0, 'immunity_period': 5000, 'max_validators': 64, 'activity_cutoff': 1388}
[16:20:57] measured 0.33611111111111114 s per block; genesis 344; DELTA 300 blocks; host block h replays mainnet block 9512656 + h; registry sha256 d3de269747e45ce84881fe8777f47cb25665bdd7610d3fef3a3bafa1716700fc
[17:15:19] window ending round 33; baselines burn_avg_12h=B1, prune_12h=B2
[17:15:19]  uid  miner             skill      se   cov rnds pool  weight  status
[17:15:19]    3  model           +0.5906  0.1101  1.00    6    -  1.0000  ELIGIBLE
[17:15:19]    5  copier          -0.3318  0.1763  0.94    6    -  0.0000  S -0.3318 <= 0.1763
[17:15:19]    4  persistence     -0.3483  0.2059  1.00    6    -  0.0000  S -0.3483 <= 0.2059
[17:15:19]    6  lazy            -1.0000  0.0000  0.00    6    -  0.0000  coverage 0.00; S -1.0000 <= 0.0050
[17:15:19]    7  replayer        -1.0000  0.0000  0.00    6    -  0.0000  coverage 0.00; S -1.0000 <= 0.0050
[17:15:19] score table sha256 d9e182b0ee8e544db90cf76777c24768947b0a27ad5af40a87db5d9269be7b4d
[17:15:19] on-chain weights of validator uid 1: [(3, 65535)]
[17:15:19] uid  0 owner        incentive 0.000000 emission 0.000000000β
[17:15:19] uid  1 validator    incentive 0.000000 emission 22.366801521β
[17:15:19] uid  2 5GTaXCfQpi   incentive 0.000000 emission 18.633427259β
[17:15:19] uid  3 model        incentive 1.000000 emission 41.000228800β
[17:15:19] uid  4 persistence  incentive 0.000000 emission 0.000000000β
[17:15:19] uid  5 copier       incentive 0.000000 emission 0.000000000β
[17:15:19] uid  6 lazy         incentive 0.000000 emission 0.000000000β
[17:15:19] uid  7 replayer     incentive 0.000000 emission 0.000000000β
[17:15:19] two validators, separate stores: 32 rounds scored by both, identical hashes: True
[17:15:19] verdict: pass (model incentive 1.0000, others max 0.0000)
[17:15:19] container forecast_localnet stopped and removed
[17:15:19] done in 56.2 min; report in .localnet/report.json
```

(uid 2 is the second validator.)

- **Identical hashes.** Both validators stored the same score-table SHA-256 for all 32 rounds they scored, and both committed the same hash for round 32 on chain (`7ee5bcdf09c1c130d357f266507c423a7339cd6e6afea55172ac4d5d9bdedeb0`). The failed first attempt also had identical hashes for all 35 of its rounds.
- **Resolution from snapshots.** 2,816 instances filed; all 1,760 instances of the 20 committed rounds resolved (96 void), from 712 recorded snapshot rows in a 3.2 MB store.
- **Weights.** The honest model holds all the incentive (1.0); persistence, the copier, the lazy miner and the replayer hold 0. The cold-start problem of the earlier lite run (persistence earning 0.0112 against an uninformed B1) is gone: persistence now scores -0.35.
- **Admission.** `registry/localnet.json` keeps `e_round_tao = 0`: localnet emission is worthless, so the forced-prune rule of MECHANISM.md 5.9 admits every instance and all 80 prune slots a round were filed.

The board in [docs/board/](board/) is built from this run's first validator store.

## Exact differences from testnet

| | Testnet (TESTNET.md) | This localnet run |
|---|---|---|
| Chain | `test.finney`, about 12 s blocks | devnet image, fast runtime, 0.335 s blocks; RPC node patched to archive state pruning |
| Keys and funds | `btcli` wallets with passwords, faucet TAO | Fresh password-less keys under `.localnet/wallets`, funded by sudo `force_set_balance` |
| Subnet lock | About τ1 | Lock floor set to τ10,000 by sudo, which seeds the pool so registrations clear reserves |
| Global limits | Chain defaults | Sudo sets admin freeze window 0, network rate limit 0, start-call delay 0, lock reduction interval 1 |
| Hyperparameters | Owner via `btcli sudo set`, rate-limited; tempo 360 | Set by `//Alice` sudo. Tempo **100**. Commit-reveal on with period 1 and `weights_version` 1, as on testnet. Weights rate limit 0, collateral lock share 0, 64 registrations per block and interval |
| Registration | `btcli subnets register` | Raw `register_limit` signed by the coldkey and submitted in the clear. bittensor 11.3.11 routes burned registrations through the MEV shield, whose decrypted extrinsic never lands on this localnet |
| Registry | `registry/testnet.json`: DELTA 1,800; prune 7-day (0.6) and 1-day (0.3); burn 1-day (0.1); window 28; history 30 days | `registry/localnet.json`: DELTA **300**; **prune 12-hour (0.9) and burn 12-hour (0.1)**; window 24; history 12 mainnet days. Rewritten at run time with the chain's genesis and measured block time, with every horizon kept at the same number of blocks |
| Source chain | Live mainnet through the archive (`SOURCE=archive`) | **Replayed mainnet panels** (`--source replay`), one mainnet block per host block, at about 36 times real time; 6-hour state resolution |
| Embargo and admission tolerances | E = 1,800 blocks, about 6 h; S4 and S5 tolerances of -600 s and +3,600 s | E = 300 blocks, about 100 s. The S4 and S5 tolerances are absolute seconds sized for 12 s blocks, so on this chain they are far looser than one round. They held here only because every miner sealed to the right round |
| Validators | 2, one stake each | 1, staked τ1,000 (2 with `--validators 2`) |
| Miners | baseline, model, copier | model, persistence, copier, lazy and replayer, each with its own coldkey, so nothing pools |
| Miner timing | `--lead-blocks 25` | `--lead-blocks 240`: commit about 60 blocks into each 300-block round |
| Weights interval | 360 blocks | 300 blocks (one round) |
| Rounds | Open-ended | 5 committed rounds; the script stops the miners after round 5 |

## Found and fixed on the way

`LagCopy` took its host round from the source block it is handed. In the simulator the host and source block numbers are the same, so it worked there. On testnet and on this localnet they are different chains' numbers, so the copier never found a round to copy and its process crashed. It now takes the round from the host's head, and a parametrised test covers both cases.

## Reproduce

```bash
uv sync
docker pull ghcr.io/raofoundation/subtensor-localnet:devnet
uv run python scripts/localnet_e2e.py          # about 31 minutes; --rounds N, --keep-container
uv run python scripts/localnet_e2e.py --validators 2 --lite --no-commit-reveal   # about 56 minutes
```

The script needs `backtest/data/*_panel.parquet` and uses ports 9944 and 9945. It writes its logs, the wallets, the run registry, the validator store and `report.json` under `.localnet/`.
