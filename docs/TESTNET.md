# Preflight Forecast: testnet runbook

Author: Adwait Keshari. Companion to [MECHANISM.md](MECHANISM.md).

**Tool.** Every command uses the `btcli` that ships with bittensor 11.3 (the SDK CLI, not the old `bittensor-cli` package). The flags below were checked against its `-h` output on 15 December 2026. Run them from a project with the SDK installed, for example `uv run btcli ...` inside `preflight/`, or install `bittensor>=11.3,<12`.

**Network.** `-n test` is `wss://test.finney.opentensor.ai:443`.

**Placeholders.** `<NETUID>`, `<VAL_HOTKEY_SS58>` and similar must be filled in from earlier outputs.

**Code.** Steps 8 and 9 run `neurons/miner.py` and `neurons/validator.py` from `preflight-forecast/`. Both take `--dry-run`, which reads the chain, prints what it would send and submits nothing, so each can be rehearsed before any wallet is funded.

## 0. What needs a human

| Step | Why only a human can do it |
|---|---|
| Wallet creation (step 1) | Mnemonics must be written down and kept offline by Adwait Keshari, never pasted into chat or committed |
| Testnet TAO (step 2) | There is no self-serve faucet that I could verify. Ask for testnet TAO in the Bittensor Discord testnet channel, or ask the hackathon organisers |
| Coldkey password prompts | `btcli` prompts interactively. Do not use `--no-password` for anything that will ever touch mainnet |

**Budget.** Ask for about **10 test TAO**:

- **Subnet creation: τ1.000 right now** (`btcli -n test subnets create-cost`, read 15 December 2026). The lock cost doubles after each subnet registration on the network and then decays, so re-check it just before creating.
- **Hotkey registrations: well under τ1 each.** A comparable fresh testnet subnet (SN721) showed a burn of τ0.2588 on 15 December 2026. A brand-new subnet starts lower, and the testnet `min_burn` is 0.0005 TAO.
- **Validator stake:** whatever you choose. Testnet `StakeThreshold` is 0.
- **Fees:** small.

## 1. Wallets

```bash
btcli wallet create -w pf-owner -H default        # subnet owner (coldkey) and owner hotkey
btcli wallet create -w pf-val   -H default        # validator 1
btcli wallet create -w pf-val2  -H default        # validator 2 (shows validators agree)
btcli wallet create -w pf-miner -H baseline       # reference baseline miner
btcli wallet new-hotkey -w pf-miner -H gbm        # reference model (strategy trend), same coldkey
btcli wallet create -w pf-copier -H default       # deliberate copier, for the demo
btcli wallet list
```

**Notes.**

- The two `pf-miner` hotkeys share a coldkey, so section 4.7 pools them. In the demo, that is the point. For a fair competition, give the reference-model miner (hotkey `gbm`) its own coldkey.
- Send the owner coldkey's ss58 address (from `btcli wallet show -w pf-owner`) when you ask for test TAO.

## 2. Fund

After test TAO arrives on `pf-owner`, spread it out:

```bash
btcli -n test wallet balance -w pf-owner
btcli -n test wallet transfer -w pf-owner --dest <PF_VAL_COLDKEY_SS58>    --amount-tao 1.5
btcli -n test wallet transfer -w pf-owner --dest <PF_VAL2_COLDKEY_SS58>   --amount-tao 1.5
btcli -n test wallet transfer -w pf-owner --dest <PF_MINER_COLDKEY_SS58>  --amount-tao 1.5
btcli -n test wallet transfer -w pf-owner --dest <PF_COPIER_COLDKEY_SS58> --amount-tao 1.5
```

## 3. Create and start the subnet

```bash
btcli -n test subnets create-cost                                  # expect about τ1
btcli -n test subnets create -w pf-owner -H default --dry-run      # preview fee and effects
btcli -n test subnets create -w pf-owner -H default                # prints the assigned netuid -> <NETUID>
btcli -n test sudo check-start --netuid <NETUID>                   # testnet StartCallDelay is 0
btcli -n test sudo start --netuid <NETUID> -w pf-owner
btcli -n test subnets show <NETUID>
```

## 4. Hyperparameters

Read the current values first, then set only what differs (MECHANISM.md section 7.1). The chain rate-limits owner hyperparameter changes (testnet `OwnerHyperparamRateLimit` = 2) and blocks them in a freeze window just before each epoch (testnet `AdminFreezeWindow` = 10). If a set fails with a rate-limit error, wait one tempo and retry. Explain any failure with `preflight tx "<message>" --network test`.

```bash
btcli -n test sudo get --netuid <NETUID>

# Defaults already match the spec on a fresh testnet subnet: tempo 360,
# commit_reveal_weights_enabled true, commit_reveal_period 1. Confirm them in the output above.

btcli -n test sudo set --netuid <NETUID> --name weights_version --value 1 -w pf-owner

# The immunity_period maximum is UNVERIFIED: dry-run first; if it is refused, use the largest accepted value
btcli -n test sudo set --netuid <NETUID> --name immunity_period --value 36000 -w pf-owner --dry-run
btcli -n test sudo set --netuid <NETUID> --name immunity_period --value 36000 -w pf-owner

# Only if the defaults were not as expected:
btcli -n test sudo set --netuid <NETUID> --name commit_reveal_weights_enabled --value true -w pf-owner
btcli -n test sudo set --netuid <NETUID> --name commit_reveal_period --value 1 -w pf-owner

btcli -n test sudo get --netuid <NETUID>                           # verify
```

## 5. Register hotkeys

```bash
btcli -n test subnets burn-cost <NETUID>
btcli -n test subnets register --netuid <NETUID> -w pf-val    -H default
btcli -n test subnets register --netuid <NETUID> -w pf-val2   -H default
btcli -n test subnets register --netuid <NETUID> -w pf-miner  -H baseline
btcli -n test subnets register --netuid <NETUID> -w pf-miner  -H gbm
btcli -n test subnets register --netuid <NETUID> -w pf-copier -H default
btcli -n test subnets metagraph <NETUID>                           # note each UID
```

**Note on burns.** Each burn registration multiplies the subnet's burn by `burn_increase_mult` (1.26 on comparable subnets), and the burn decays back with a 360-block half-life. Spacing the registrations a few minutes apart keeps them cheap.

## 6. Stake the validators

```bash
btcli -n test stake add -w pf-val  --hotkey <VAL_HOTKEY_SS58>  --netuid <NETUID> --amount-tao 1
btcli -n test stake add -w pf-val2 --hotkey <VAL2_HOTKEY_SS58> --netuid <NETUID> --amount-tao 1
btcli -n test subnets metagraph <NETUID>                           # both validators hold stake
```

## 7. Publish the target registry hash (owner)

The owner hotkey commits the SHA-256 of `registry/testnet.json` (the testnet registry; `registry/v1.json` is the production one) as a plaintext field (MECHANISM.md section 2.2). `btcli call` reaches any pallet call, and `--signer hotkey` makes the hotkey sign it.

**Precondition.** The owner hotkey must hold a UID on the subnet (`AccountNotAllowedCommit` otherwise). Subnet creation registers it. Confirm in the metagraph.

```bash
HASH=$(shasum -a 256 registry/testnet.json | cut -d' ' -f1)
btcli -n test call Commitments.set_commitment \
  --args "{\"netuid\": <NETUID>, \"info\": {\"fields\": [{\"Sha256\": \"0x$HASH\"}]}}" \
  -w pf-owner -H default --signer hotkey --dry-run
# then again without --dry-run
btcli -n test query commitments --netuid <NETUID>                  # the owner row shows sha256:0x...
```

## 8. Run the miners

Miners only commit, so there is no port, axon or public IP.

```bash
cd preflight-forecast
uv sync
NETWORK=test NETUID=<NETUID> WALLET=pf-miner  HOTKEY=baseline uv run python neurons/miner.py --strategy persistence
NETWORK=test NETUID=<NETUID> WALLET=pf-miner  HOTKEY=gbm      uv run python neurons/miner.py --strategy trend
NETWORK=test NETUID=<NETUID> WALLET=pf-copier HOTKEY=default  uv run python neurons/miner.py --strategy lag-copy --copy-hotkey <GBM_HOTKEY_SS58>
```

**A lite node is enough for a miner too.** `SOURCE` defaults to `finney` for miners: they read only state within 200 blocks of the source head (`--state-window`), record what their features will read later on a 300-block grid (the subnet map and the neuron table of every subnet a prune family draws from, plus each family's own due points and every round's open) into the `source_snapshots` table of `--snapshots` (default: the `--source-cache` file), and read history from there. A history block that was never recorded is served from the newest recorded block at most `--snapshot-tolerance` (300) blocks before it. No archive is read.

- **Warm-up.** Until the set holds a day, history-dependent features take their neutral value: the 1-day incentive change is 0, the prune model has no training rows so the trend miner sends the chain's own rule (Poisson registrations at the last day's rate against the UID's place in the pruning order), and a burn average with missing samples averages the ones on hand. A fresh miner is therefore weaker for its first day and a half (one day of features plus the 12-hour horizon before its first training outcome), but it commits every round. `--seed-snapshots <file>` copies another snapshot set in at start, read only; a validator's store records the same grid, so `--seed-snapshots validator.sqlite` skips most of the warm-up.
- **Start inside a round.** The instance set is fixed at the round's open. A miner started more than 200 blocks after the open cannot read it from a lite node, so it logs that and commits from the next round (a seed set or `SOURCE=archive` covers that round).
- **Always commits.** A slot the strategy cannot compute (a read refused, history missing) falls back to the family baseline, then to the warm-up forecast, and abstains only when all three fail. Each round logs how many slots came from where. Slots still pending when the cutoff is close skip the strategy.
- **`SOURCE=archive`** keeps the lite node for recent state and reads the public archive only for history blocks still missing. After any refusal (`budget_exhausted`, state discarded) it serves snapshots alone for ten minutes, so a metered archive never stalls a round.

**What a miner does each round** (MECHANISM.md section 3.1):

1. Read the instance set at `O_r`.
2. Forecast.
3. Seal with `bt.timelock.encrypt(P, reveal_round=round_at(t_C_est + E))`.
4. Submit `bt.calls.Commitments.set_commitment` through `submit_call(..., signer="hotkey")`.
5. Never commit round `r + 1` before `C_r`.

**Check it worked:**

```bash
btcli -n test query commitments --netuid <NETUID>
```

Miner rows show `status: sealed` with a `reveals_at` time about one round after the cutoff.

## 9. Run the validators

```bash
NETWORK=test SOURCE=finney NETUID=<NETUID> WALLET=pf-val  HOTKEY=default uv run python neurons/validator.py
NETWORK=test SOURCE=finney NETUID=<NETUID> WALLET=pf-val2 HOTKEY=default uv run python neurons/validator.py --store validator2.sqlite
```

**Networks.** `NETWORK` is the host chain, where commitments and weights live. `SOURCE` is the chain being forecast: mainnet, because that is where the real economics happen. **A lite node is enough.** `finney` is the public mainnet entrypoint; any lite node works. The validator reads only state within 200 blocks of the source head (`--state-window`) and records what its families will need later (round opens and cutoffs, resolve blocks, the prune history grid, burn samples) into the `source_snapshots` table of its own store, then resolves from there (MECHANISM.md 6.3). Keep it running. After an outage longer than the window (a dropped connection, a laptop that slept), an exact read it never recorded is asked of the node anyway, up to `--state-reach` (7,200) blocks back, and the snapshotter backfills the grid points it missed: `finney` served state 3,000 blocks back when measured. A dropped connection is retried, never recorded as missing; only state the node no longer holds voids an instance. Miners do the same for a round's open, asking again every poll until 13 blocks before the cutoff; then they draw the set from recorded state at most 50 blocks before the open and commit B1 in every slot. A weight set whose connection drops is retried with backoff after checking `LastUpdate`, so it is never sent twice. `--no-snapshots` restores the old behaviour, which needs an archive (`SOURCE=archive`) for 30 days of history.

**What a validator does:**

1. Record source snapshots as the head passes them, and snapshot `CommitmentOf` at every `C_r`.
2. Decrypt locally after the reveal round.
3. Resolve truth on the source chain.
4. Score.
5. Once a round's inputs settle, hash its score table, log `round r score table sha256 ...`, and commit it as a `Sha256` field plus `Raw` bytes `pf-round:<r>`.
6. Call `bt.SetWeights(..., version_key=1)` once per tempo. Commit-reveal is on, so the SDK sends a timelocked commit, and the chain reveals it one tempo later.

**Check it worked:**

```bash
btcli -n test query commitments --netuid <NETUID>      # both validators show the SAME sha256 for the same pf-round
uv run python scripts/recompute_round.py <ROUND> --snapshots validator.sqlite --netuid <NETUID> --network test
uv run python scripts/board.py --store validator.sqlite --source "testnet netuid <NETUID>"   # docs/board/ for GitHub Pages
btcli -n test subnets metagraph <NETUID>               # after a tempo: incentive on the eligible miner(s)
preflight doctor <MINER_HOTKEY_SS58> --netuid <NETUID> --network test
```

## 10. Expected demo timeline (testnet schedule: DELTA = 1,800 blocks, about 6 h)

| Time after the first cutoff | What you should see |
|---|---|
| 0 | Sealed commitments from 3 miners |
| about 6 h | The first round is revealed; validators log the decrypted payloads; the copier's lag-copy appears from round 2 onward |
| about 1 day | 1-day families resolve; first skill numbers |
| about 3 to 4 days | Burn-in complete (`N_MIN` = 3 on testnet); the reference-model miner (hotkey `gbm`, strategy `trend`) becomes eligible if it beats the baseline; the baseline and copier miners sit at weight 0 |
| until 12 Jan | The leaderboard and the identical validator score hashes are the demo evidence |

**Expected weights while no miner is eligible.** All weight goes to the owner UID (MECHANISM.md section 4.8). That is correct behaviour, not a bug.

## 11. Troubleshooting

| Symptom | Likely cause | Fix |
|---|---|---|
| `AccountNotAllowedCommit` | the hotkey is not registered on `<NETUID>` | step 5 |
| `SpaceLimitExceeded` | more than 3,100 bytes committed this epoch window | commit less often; one commit per round is enough |
| A miner row shows `status: failed` | malformed timelock field (`TimelockRevealFailed`) | rebuild with `sealed.encrypted` and `sealed.reveal_round`, not `sealed.hex()` |
| Weights rejected for their version | the validator's `version_key` is older than `weights_version` | update the validator |
| `sudo set` rejected | rate limit, freeze window or out-of-range value | wait one tempo; dry-run; `btcli explain <code>` |
| Any failed transaction | | `preflight tx "<error text>" --network test` |

## 12. Moving a running subnet to a new registry (netuid 726, registry v2, 17 December 2026)

**Why.** The first registry (`testnet_demo.json`: 12-hour prunes on the 5 full subnets with the most pool TAO) drew 280 resolved prune instances and none was pruned: those subnets had no registrations in the last day. B1 sat near 0.01 and nothing could beat it, so honest skill was 0 by construction and the owner burned every weight. Replaying that exact rule on the 90-day mainnet panel gives the same answer (2.2% event rate, reference miner −0.17). The lesson: check the event rate of the instance rule on recent data before going live, not only the model's skill on a convenient universe.

**What v2 changes** (`registry/testnet_v2.json`): one family, `prune_24h`, with `select: churn`. At each open it ranks the 20 full subnets with the most pool TAO by how many UIDs registered over the last day, keeps the 10 with the most (at least one registration each; ties by pool TAO), and asks about the 8 UIDs first in each one's pruning order. Burn is dropped: on these subnets it was flat and the reference miner sent B1 anyway. Rounds stay 300 blocks; history stays 1 day, so a lite node can still record it.

**Validated before deploying.** `uv run python backtest/testnet_v2.py registry/testnet_v2.json` replays the rule with the miners' and validator's own code on the panel. Over 11 weekly windows the event rate is 22.3% (17.9 to 30.1% by week), the reference miner scores +0.349 ± 0.076 (worst week +0.274), persistence −0.430, the lag copier −0.257 and the lazy miner −1.000. Every rule tried is in `backtest/results/testnet_v2.md`.

**The switch, with no new registrations:**

```bash
uv run python scripts/testnet_deploy.py redeploy --template registry/testnet_v2.json --out run/registry_v2.json
# a genesis 30 blocks ahead and the new hash committed by the owner hotkey (only the commitment fee)
```

Then relaunch every neuron on `registry_v2.json`, the validator on a **fresh store** (`validator_v2.sqlite`; a store pins the registry hash it started with) seeded with the old store's recorded chain state, and the miners on new snapshot files seeded from it. `run/supervise.sh` holds the arguments; it reads them once, so restart the supervisor itself (`python3 run/detach.py /bin/zsh run/supervise.sh`) after stopping the old loop.

**What to expect.** Miners commit from round 1. B1 for the new subnets needs one day of history plus one 1-day horizon recorded by the fresh store, so v2's first scored instances resolve about two days after genesis (block 8,680,918), and the burn-in (`N_MIN` = 3 rounds) follows within hours.
