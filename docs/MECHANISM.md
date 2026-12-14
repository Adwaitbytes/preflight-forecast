# Preflight Forecast: incentive mechanism specification

Version 1.0, 15 December 2026. Author: Adwait Keshari.
Track 1 ("Build a Subnet"), 2026 Bittensor Global Hackathon.

Preflight Forecast is a Bittensor subnet where miners forecast future Bittensor network quantities, such as next week's pay per seat on a subnet, tomorrow's registration burn, or the chance a UID is pruned within 7 days. Validators score each forecast against public chain state once its horizon has passed. Miners never serve an axon and validators never query one. Everything goes through the chain. Forecasts are sealed with drand timelock encryption inside on-chain commitments. Validators decrypt them after the cutoff, read the truth from an archive node, and set weights with commit-reveal.

The design has five load-bearing ideas:

1. **Pay only for information the chain cannot compute yet.** The baseline already contains everything a validator could compute alone: the current state, its persistence, and Preflight's exact next-epoch projection. A miner earns only for skill above that baseline.
2. **Seal with timelock, not hash-and-reveal.** The chain and drand open the forecast. A miner never has to reveal it, so nobody can withhold a reveal.
3. **Bind every payload to its hotkey and round.** A copied ciphertext opens to someone else's name and scores nothing.
4. **Use one deterministic function of public data.** Validators read the same blocks and the same drand rounds, apply the same formulas and get the same weights.
5. **Bound the reward from manipulation below its cost.** A target is admitted only if moving its outcome costs more than the most emission that move could earn.

---

## 0. Verified platform facts

Each fact below was checked against the installed SDK (bittensor 11.3.0, at `preflight/.venv/lib/python3.13/site-packages/bittensor/`, called `SDK/` below) or read live from testnet (`wss://test.finney.opentensor.ai:443`, runtime spec 502, block 8,661,425, 14 December 2026). Anything not verified is marked **UNVERIFIED**.

### 0.1 Commitments pallet

| Fact | Source |
|---|---|
| Call: `Commitments.set_commitment(netuid, info)`, where `info = {"fields": [Data, ...]}` | `SDK/_generated/calls.py`, class `Commitments`; built with `bt.calls.Commitments.set_commitment` |
| Submitted with `client.submit_call(call, wallet, signer="hotkey")` | `SDK/client.py` `Client.submit_call`; `SDK/sync.py` `SyncClient.submit_call` |
| The signing hotkey must be registered on the netuid, otherwise `AccountNotAllowedCommit` | `SDK/error_descriptions/commitments.py` |
| `MaxFields` = 3 fields per commitment | testnet constant `Commitments.MaxFields` |
| `MaxSpace` = 3,100 bytes per account per subnet epoch window. Each call consumes at least 100 bytes. Usage is tracked in `UsedSpaceOf {last_epoch, used_space}` | testnet storage; `SDK/error_descriptions/commitments.py` (`SpaceLimitExceeded`) |
| `InitialDeposit` = 0, `FieldDeposit` = 0, so commitments need no deposit, only the transaction fee | testnet constants |
| Data variants that compose: `Raw0..Raw128` (Raw129 is rejected), `BigRaw`, `Sha256` and other hashes, `TimelockEncrypted {encrypted, reveal_round}`, `ResetBondsFlag` | composed live with `client.compose` on testnet |
| `TimelockRevealFailed` is a terminal state that only the runtime writes, kept for audit | `SDK/error_descriptions/commitments.py`; observed on testnet SN222 |
| Storage: `CommitmentOf(netuid, hotkey) -> {deposit, block, info}`, `RevealedCommitments(netuid, hotkey) -> Vec<(bytes, reveal_block)>`, `TimelockedIndex` | `SDK/_generated/storage.py` class `Commitments` |
| The chain decrypts timelocked commitments itself and appends to `RevealedCommitments`. History is capped at 10 entries per hotkey on testnet. The `CommitmentOf` entry is dropped once fully revealed | `SDK/metagraph.py` `NeuronCommitment` docstring; 246 testnet entries, max history length 10 |
| A 997-byte `TimelockEncrypted.encrypted` field is accepted on chain (testnet SN708, block 8,654,407) | testnet storage |
| Upper bound on `TimelockEncrypted.encrypted`: 1,024 bytes | **UNVERIFIED** (subtensor source constant, not checked against runtime 502). The design keeps payloads at or below 960 bytes |
| Reads: `client.subnets.commitments(netuid, block=...)` returns `NeuronCommitment` with `.block`, `.encrypted`, `.reveal_round`, `.revealed`, `.status`; also `identity.commitment`, `identity.revealed_commitment` | `SDK/namespaces.pyi`, `SDK/reads/identity.py`, `SDK/metagraph.py` |
| Historical reads work: `client.query_map(storage.Commitments.CommitmentOf, [netuid], block=b)` succeeded at 300, 7,200 and 50,400 blocks back on testnet, through the SDK's archive fallback | live probe |

### 0.2 Timelock encryption

| Fact | Source |
|---|---|
| `bittensor.timelock.encrypt(data, reveal_in= / reveal_at= / reveal_round=)` returns `Timelocked(ciphertext, reveal_round)`. It uses drand quicknet: genesis 1,692,803,367, 3 s per round | `SDK/timelock.py` |
| For `set_commitment`, pass `sealed.encrypted` (the inner TLE bytes) and `sealed.reveal_round` | `SDK/timelock.py` `Timelocked.encrypted` docstring |
| Plaintext overhead is about 244 bytes: a 600-byte plaintext gives 844 inner bytes | local measurement |
| **Validators can decrypt the on-chain fields themselves.** The portable envelope is `SCALE_compact(len(inner)) + inner + u64_le(reveal_round)`. Rebuilding it from chain fields and calling `timelock.decrypt` returned the original plaintext | local test: rebuilt envelope byte-equal to `sealed.ciphertext`, decrypt succeeded |
| Decryption needs the drand round signature, fetched over HTTP. A wrong signature cannot decrypt (AES-GCM authentication), so every validator either gets the same plaintext or fails | `SDK/timelock.py` `decrypt` |
| `timelock.round_at(when)`, `timelock.reveal_time(round)` and `timelock.current_round()` are exact local arithmetic | `SDK/timelock.py` |

### 0.3 Weights

| Fact | Source |
|---|---|
| `bt.SetWeights(netuid, uids, weights, version_key=...)` sends plain `set_weights` when commit-reveal is off. When it is on, it sends a drand-timelocked `commit_timelocked_mechanism_weights`, which the chain reveals itself | `SDK/intents/weights.py` (`SetWeights`, `_build_timelocked`, `DEFAULT_COMMIT_REVEAL_VERSION = 4`) |
| `version_key` must not be older than the subnet's `weights_version` | `SDK/intents/weights.py` docstring; `btcli weights set --version-key` help |
| A fresh testnet subnet defaults to `commit_reveal_weights_enabled = True` and `commit_reveal_period = 1`, Yuma 3 | `subnet_hyperparameters` on testnet SN721 |
| Testnet `StakeThreshold` (minimum stake to set weights) = 0 | testnet storage |

### 0.4 Subnet creation and hyperparameters

| Fact | Source |
|---|---|
| `bt.RegisterSubnet` wraps `register_network`, and `bt.StartCall(netuid)` activates the subnet | `SDK/intents/registration.py` |
| CLI: `btcli subnets create`, `btcli subnets create-cost`, `btcli sudo check-start`, `btcli sudo start`, `btcli sudo set --netuid --name --value`, `btcli subnets register --netuid`, `btcli stake add`, `btcli weights set`, `btcli query commitments --netuid`, `btcli call Pallet.function --args --signer hotkey` | `preflight/.venv/bin/btcli -h` (SDK CLI) |
| Testnet subnet creation cost today: **τ1.000** (`NetworkMinLockCost` = 1 TAO, `NetworkRateLimit` = 720 blocks, `StartCallDelay` = 0) | `btcli -n test subnets create-cost`; testnet storage |
| Mainnet subnet creation cost today: **τ258.23** | `btcli -n finney subnets create-cost` |
| Owner-settable hyperparameters include `tempo` (360 to 50,400, at most one change per 360 blocks), `immunity_period`, `commit_reveal_weights_enabled`, `commit_reveal_period`, `weights_version`, `min_burn`, `max_burn`, `burn_half_life`, `burn_increase_mult` | `SDK/intents/hyperparameters.py` `OWNER_HYPERPARAMETERS`; `SDK/hyperparams.py` |
| `OwnerHyperparamRateLimit` = 2, `AdminFreezeWindow` = 10 on testnet | testnet storage. The exact unit of each (tempos or blocks) is **UNVERIFIED** |
| Burn registration multiplies the burn by `burn_increase_mult`, which is 1.26 on testnet SN721 and mainnet SN64. The burn then decays toward its floor with `burn_half_life` = 360 blocks | `SDK/hyperparams.py`; live reads |
| Maximum owner-settable `immunity_period` | **UNVERIFIED** (no `MaxImmunityPeriod` storage item found). The runbook dry-runs it first |

### 0.5 Consequence: no axon

Commitments are the only channel this design needs. Miners need a registered hotkey and one `set_commitment` per round. Validators need chain reads, drand reads and `SetWeights`. The scaffold that `preflight new` generates (`preflight/src/preflight/scaffold/template/package/{miner,validator}.py`) serves an axon with `bt.ServeAxon` and queries it over signed HTTP. This subnet drops that path completely, which removes:

- open ports;
- DDoS against miners;
- validator-specific answers;
- timeouts;
- most of the operating cost.

---

## 1. Why this needs competing miners

Preflight already computes the next epoch exactly: it matched 256 of 256 seats on SN19. The next epoch is a pure function of the current state (weights, stakes, bonds, hyperparameters). **This subnet never asks miners for that.** Any quantity a validator can compute from state at the cutoff block is part of the baseline, so recomputing it earns a skill of zero by construction (section 4.3).

What a single validator cannot compute is a quantity several tempos ahead. That depends on thousands of independent agents who have not acted yet:

- validators re-weighting;
- stakers moving TAO between subnets, which changes alpha prices and emission shares;
- new registrations and deregistrations;
- owners changing hyperparameters;
- events off chain: a subnet's GitHub going quiet, an exchange listing, an announcement on Discord.

Forecasting these well takes models, data collection and judgment. Different miners will use different signals, and a proper scoring rule pays whoever is best calibrated. That is a real market for information. The deterministic part goes into the baseline for free, and emission pays only for the residual.

### 1.1 Target admission rules

A target family enters the registry only if all five rules hold. The parallel backtest checks rules A1 and A3.

- **A1, not computable.** The horizon is at least 2 tempos, and on historical data the frozen-state projection (persistence plus Preflight's deterministic epoch projection) leaves material uncertainty: its CRPS is at least 20% of the CRPS of climatology. If the frozen projection already explains nearly everything, there is nothing to pay miners for.
- **A2, resolvable.** Ground truth is a deterministic read of public chain state at a block number fixed in advance.
- **A3, costly to manipulate.** The bound in section 5.9 holds.
- **A4, demanded.** The target answers a question Preflight users already ask, such as "should I mine this subnet?", "when should I register?" or "is my UID at risk?".
- **A5, fits.** The whole registry encodes within the payload budget (section 3.4).

---

## 2. Task definition and target encoding

### 2.1 Chains, rounds and blocks

- The **host chain** is where the subnet lives: testnet for the hackathon, finney later. Commitments, weights and the round schedule use host blocks.
- The **source chain** is where the forecast quantities live: always finney mainnet. On mainnet, host and source are the same chain.
- A **round** `r` has a submission window of host blocks `(C_{r-1}, C_r]`, where:

```
C_r = G + r * DELTA
```

`G` is a genesis block fixed in the registry, and `DELTA` is the round length (production: 7,200 blocks, about 24 h; testnet demo: 1,800 blocks, about 6 h).

- `t_C(r)` is the timestamp of host block `C_r`, read from the Timestamp pallet (`client.timestamp(block)`).
- The **instance set** of round `r` is fixed at host block `O_r = C_{r-1}`, the opening of the window, so miners know exactly what to forecast for the whole window. For example, "the 10 non-immune UIDs with the lowest pruning score on SN19 at `O_r`".
- **Information cutoff.** A forecast in round `r` may use anything observed before `t_C(r)`.
- **Resolution.** An instance with horizon `h` seconds resolves at the first source block whose timestamp is at least `t_C(r) + h`. That block, `T`, is found by binary search over source block timestamps, which is deterministic. On mainnet this is about `C_r + h / 12`.
- **Finality.** Validators read truth only after `T + 32` blocks are finalized.

### 2.2 Target registry

The registry is a versioned JSON file in the repo (`registry/v1.json`). Its SHA-256 is published by the owner hotkey as a plaintext `Sha256` commitment field on the subnet, so every miner and validator can confirm they use the same file. Each entry looks like this:

```json
{
  "id": "pay_per_seat_7d",
  "kind": "quantile",
  "family_size": 8,
  "instances": "top 8 subnets by miner emission at O_r, excluding the host netuid",
  "quantity": "median over miner UIDs of alpha incentive per UID over the 7,200 source blocks ending at T, in TAO at the T spot price",
  "transform": "log",
  "horizon_s": 604800,
  "baseline": "persistence_quantiles",
  "weight": 0.4
}
```

Each entry is one of two kinds.

- **`quantile` (continuous).** The miner sends `K = 5` quantiles at levels `tau = (0.05, 0.25, 0.50, 0.75, 0.95)`. `transform` is `log` for positive, heavy-tailed quantities (burn, pay, price) and `identity` otherwise. Scoring happens in transformed space, so relative errors are comparable across subnets of very different sizes.
- **`prob` (binary).** The miner sends one probability that the event happens in `(t_C(r), t_C(r) + h]`.

**Example families.** The backtest picks the final set and weights.

| id | kind | horizon | resolves as |
|---|---|---|---|
| `pay_per_seat_7d` | quantile, log | 7 d | median TAO pay per miner UID over the last day before `T`, per subnet |
| `burn_avg_1d` | quantile, log | 1 d | **mean** of the registration burn sampled every 300 blocks over the 7,200 blocks before `T` (24 samples; section 5.9 explains why it is a mean) |
| `prune_7d` | prob | 7 d | UID `u`'s hotkey at `O_r` is no longer registered at `T` |
| `probation_1d` | quantile, log | 1 d | `burn_avg_1d` on a wider set of subnets, used for burn-in (section 4.6) |

**Changing the registry.** New families take effect only from round `r + 2` after the owner commits the new hash, so miners get at least one full round of notice. The host netuid is always excluded from every family.

### 2.3 Why quantiles and probabilities

Quantiles carry the whole predictive distribution in 5 numbers. They are cheap to score with the pinball loss, which is strictly consistent for each quantile, and averaging over levels approximates the CRPS. Probabilities scored with the Brier score are bounded, and that bound matters for manipulation (section 5.9). The log score is unbounded, and one confident miss would dominate a whole window.

---

## 3. Submission and sealing

### 3.1 What a miner does each round

1. Read the instance set at `O_r` (public, deterministic, and served by the Preflight API for convenience).
2. Build the payload `P` (section 3.4).
3. Choose the reveal round:

```
reveal_round = timelock.round_at(t_C_est(r) + E)
```

`t_C_est(r)` is the miner's estimate of the cutoff time (current time plus remaining blocks times 12 s). `E` is the embargo, equal to `DELTA` in seconds.

4. Seal and commit:

```python
sealed = bt.timelock.encrypt(P, reveal_round=reveal_round)
call = bt.calls.Commitments.set_commitment(
    netuid=NETUID,
    info={"fields": [{"TimelockEncrypted": {"encrypted": "0x" + sealed.encrypted.hex(),
                                            "reveal_round": sealed.reveal_round}}]},
)
sub.submit_call(call, wallet, signer="hotkey")
```

5. A miner may re-commit any number of times before `C_r`, within `MaxSpace`. The commitment in storage at block `C_r` is the one that counts.
6. The miner must **not** commit round `r + 1` before `C_r`, because that overwrites round `r`. The reference miner enforces this.

### 3.2 Cutoff and snapshot

At host block `C_r`, the validator takes a snapshot:

```python
client.query_map(storage.Commitments.CommitmentOf, [NETUID], block=C_r)
```

The same snapshot can be taken later from an archive node (verified up to 7 days back on testnet). A commitment in the snapshot is **admissible for round `r`** only if every check passes:

| # | Check | Rejects |
|---|---|---|
| S1 | The hotkey holds a UID at `C_r` | deregistered keys |
| S2 | `C_{r-1} < commitment.block <= C_r` | stale commitments left over from earlier rounds |
| S3 | Exactly one `TimelockEncrypted` field, `len(encrypted) <= 960` | malformed commitments, oversized griefing |
| S4 | `reveal_time(reveal_round) >= t_C(r) + E - 600 s` | forecasts readable before the embargo ends, which would hand copiers fresh information |
| S5 | `reveal_time(reveal_round) <= t_C(r) + E + 3600 s` | forecasts hidden indefinitely |
| S6 | Its `encrypted` bytes are not identical to an earlier admissible commitment (if `commitment.block` ties, both are void) | replayed ciphertexts |

### 3.3 Reveal and verification

Once `reveal_round` is published, the validator rebuilds the envelope and decrypts it locally:

```
SCALE_compact(len) + encrypted + u64_le(reveal_round)
```

Decryption is verified to work in section 0.2. It does not depend on the chain's own reveal (`RevealedCommitments`), which is lost if a miner overwrites before the reveal round. When the chain's reveal is present, validators log a cross-check.

The plaintext must then parse (section 3.4), and it must pass two more checks:

- **V1, round.** `P.round == r`.
- **V2, binding.** `P.bind == blake2b_64(hotkey_pubkey || u16 netuid || u32 r || registry_hash[:8])`.

Because AES-GCM authenticates the ciphertext, nobody can edit the tag inside someone else's ciphertext. A replayer therefore gets a payload naming the original miner, and it fails V2.

### 3.4 Payload format (v1, little-endian, fixed layout)

```
magic "PF" (2) | version u8 (1) | round u32 (4) | bind 8 bytes (8)          = 15 bytes
for each slot in registry order:
  quantile slot: K x float32 (20 bytes); all NaN = abstain
  prob slot:     u16, p = v / 65534; 0xFFFF = abstain                       (2 bytes)
```

**Budget.**

- 960 inner bytes minus about 244 bytes of overhead leaves about 716 bytes of plaintext.
- One field therefore holds up to 20 quantile slots and 150 prob slots: `15 + 400 + 300 = 715`.
- With `MaxFields = 3` and `MaxSpace = 3,100`, a later version could split the payload across up to 3 fields and still commit once per round.

**Parsing rules.**

- Quantiles are sorted before scoring. Sorting never increases pinball loss, so it is a safe, deterministic repair.
- Non-finite values other than an all-NaN abstain make the slot an abstain.
- Probabilities are clipped to `[0.001, 0.999]`.

### 3.5 Missed or failed reveal

A miner never has to send a reveal, so there is nothing to withhold. Every failure mode is local to the miner who caused it:

- no commitment;
- an inadmissible commitment (checks S1 to S6);
- undecryptable bytes, or a chain `TimelockRevealFailed`;
- a parse error, or a failed V1 or V2.

The validator treats each of these as **abstaining on every slot**. An abstention is scored as twice the baseline loss (section 4.4). Nobody else's score changes.

---

## 4. Scoring

All arithmetic uses Python `float` (IEEE 754 double) over inputs sorted by `(target, round, instance, uid)`, with no vectorised reductions whose order can vary. Section 5.8 explains why this makes validators agree to the bit.

### 4.1 Per-instance loss

Write `g` for the registry transform (`log` or `identity`). For the log transform, values are floored at `1e-9` first.

**Quantile slot.** The loss is the mean pinball loss over the `K` levels:

```
rho_tau(u) = u * (tau - 1[u < 0])
L(q, y)    = (1/K) * sum_{k=1..K} rho_{tau_k}( g(y) - g(q_k) )
```

The pinball loss is strictly consistent for each quantile, and `2 * L` approximates the CRPS.

**Prob slot.** The loss is the Brier score:

```
L(p, o) = (p - o)^2,   o in {0, 1}
```

### 4.2 Baselines (public, deterministic, free)

For each instance there is a public reference forecast `b`, computed by validators from chain data available at `t_C(r)`. "Persistence" includes Preflight's frozen-state projection wherever one exists.

- **B1, persistence quantiles (`quantile` slots).**
  - Let `z = g(y_C)`, the value at the last source block before `t_C(r)`. For targets with a deterministic next-epoch part, `y_C` is Preflight's projection of the next epoch, not the last epoch, so the computable step is already in the baseline.
  - Let `D` be the multiset of historical changes `g(y_t) - g(y_{t-h})` for the same instance family, sampled once per round over the trailing 30 days.
  - Then `b_k = g^{-1}( z + Q_{tau_k}(D) )`, where `Q` is the type-7 linear-interpolation empirical quantile, implemented in pure Python.
- **B1, climatological rate (`prob` slots).**
  - `b = clip( (events + 1) / (n + 2), 0.01, 0.99 )` over the instances of the same family and bucket that resolved in the trailing 30 days.
  - For example, buckets are pruning-score rank deciles at `O_r`.
- **B2, lagged public ensemble.**
  - The slot-wise median of all valid forecasts revealed for round `r - 1`, moved forward by the persistence change `g(y_C(r)) - g(y_C(r-1))` (for prob slots, the median probability).
  - B2 exists only when at least 3 miners revealed a valid `r - 1` forecast for that slot.

**The baseline for a target family** in a window is whichever of B1 and B2 had the lower total loss over the previous window. Ties and missing B2 fall back to B1. The choice is deterministic, so copying anything public (persistence, the projection, or the revealed consensus) scores about zero.

### 4.3 Skill per target family, ratio of sums

For miner `i`, family `k` and the set `R_k` of resolved instances in the window:

```
SS_{i,k} = clip( 1 - sum_{n in R_k} L_{i,n} / max( sum_{n in R_k} L_{b,n}, eps_k ),  -1, 1 )
```

`eps_k` is 1e-6 times the family's typical loss scale, taken from the backtest.

The sum is pooled before the ratio, so one near-perfect baseline instance cannot blow up the score. The baseline does not depend on miner `i`, so for each instance this is a positive affine transform of `L_{i,n}`. That keeps the per-instance incentive strictly proper: a miner minimises its expected loss by reporting its true belief.

### 4.4 Abstentions and coverage

A missing or abstained instance is scored as `L_{i,n} = 2 * L_{b,n}`. That equals a skill of -1 on that instance. This blocks cherry-picking only the easy instances while still letting an honest miner skip a slot it cannot model, at a known price.

`coverage_i` is the fraction of instances in the window with a valid, non-abstain forecast.

### 4.5 Aggregation over a rolling window

- **Window.** `W = 14` rounds. An instance belongs to the window of the round in which it **resolves**, so long horizons enter late. Ground truth is always delayed, and the window simply slides when truth arrives.
- **Overall skill:**

```
S_i = sum_k omega_k * SS_{i,k}
```

The `omega_k` are the registry weights, and they sum to 1.

- **Standard error.** Compute the per-round skill `s_{i,r}` (the same formula restricted to one resolution round), then:

```
SE_i = stdev_r(s_{i,r}) / sqrt(#rounds)
```

### 4.6 Burn-in for new miners

A miner is **eligible** only when all of these hold:

- at least `N_MIN = 5` resolution rounds in its window, where only 1-day horizon families (`probation_1d`, `burn_avg_1d`) count toward the minimum, so a new miner can qualify in about 7 days instead of 14;
- `coverage_i >= 0.8`;
- `S_i > max(S_MIN, Z * SE_i)`, with `S_MIN = 0.005` and `Z = 1.0`.

The significance gate stops a miner from winning on a lucky streak. A lazy baseline copier has `S` near 0, so it fails the gate.

`immunity_period` is set to cover the burn-in (section 7), so new miners are not pruned while they cannot yet be scored.

### 4.7 Duplicate and same-owner pooling

Build an undirected graph over miners, and union-find its connected components:

- **Same coldkey.** Connect two miners whose hotkeys have the same owner coldkey (`neurons.hotkey_owner`).
- **Near duplicate.** Connect two miners whose round payloads are near-identical in at least 50% of shared rounds in the window. Near-identical means at least 95% of shared non-abstain slots fall within tolerance (`|g(q) - g(q')| <= 1e-3` per quantile, `|p - p'| <= 1e-3`).

Within each component, only the member with the highest `S` (ties go to the lowest UID) stays eligible. Sealed payloads cannot be copied within a round, so near-identical payloads mean either one operator or the same public model. Neither deserves more than one share.

### 4.8 Scores to weights

Let `E` be the set of eligible miners after pooling.

```
if E is empty:
    w[owner_uid] = 1          # the owner burns the alpha received; see 6.4
else:
    w_i = exp( BETA * (S_i - max_{j in E} S_j) ) / sum_{j in E} exp( BETA * (S_j - max_E S) )   for i in E
    w_i = 0                                                                                    otherwise
```

Default `BETA = 20`. A skill gap of 0.05 gives a weight ratio of e (about 2.7). The backtest tunes `BETA` on the observed spread of `S`.

Weights are quantised to u16 by the SDK's `normalize` in `SDK/intents/weights.py`, with deterministic tie order by UID.

**Why a moderate softmax rather than winner-take-all.** A tournament payout is not strictly proper. Winner-take-all rewards variance: forecasting more extremely than you believe raises your chance of finishing first (Lichtendahl and Winkler, 2007). A moderate `BETA` combined with long windows of many instances keeps that gain small. Exaggerating spreads the variance across many instances while costing expected loss on every one of them. Section 8 states the residual risk.

---

## 5. Attacks and defences

### 5.1 Copying other miners

- **Same round.** Impossible. Payloads are timelock-sealed until `t_C(r) + E`, and checks S4 and S5 reject anything readable earlier.
- **Replaying someone's ciphertext.** Fails. The binding tag names the original hotkey (V2), and identical bytes are voided (S6).
- **Lag-copying revealed forecasts.** Round `r` forecasts reveal about one round after the cutoff, so a copier's input is at least `DELTA + E`, roughly 2 days, stale. The lagged consensus is baseline B2, so copying it scores about zero. Copying the single best lagged miner can still beat B2 slightly on slow-moving targets. That residual is bounded by how much the best miner beats the consensus, minus the cost of 2 days of staleness. Section 8 lists it as open.

### 5.2 Sybils and hedging with many variants

An attacker registers `M` hotkeys that submit spread-out variants, hoping one gets lucky. Five defences stack:

1. **Cost.** Each hotkey pays a registration burn, and each burn multiplies the next one by `burn_increase_mult` (1.26).
2. **Same-owner and near-duplicate pooling** (section 4.7).
3. **The significance gate** `S > SE`.
4. **The law of large numbers.** With `n` independent instances, the best of `M` random variants beats its expectation by about `sigma * sqrt(2 ln M) / sqrt(n)`. With 14 rounds and dozens of instances per round, `n` is in the hundreds, so this gain shrinks while every perturbed variant pays a strictly positive expected loss under a proper score.
5. **A moderate `BETA`.**

On mainnet, `min_burn` can also be raised to set a price per seat.

### 5.3 Validators copying weights

- **Commit-reveal is enabled.** Weights are drand-timelocked by `SetWeights` and revealed one tempo later, so a copier always uses the previous tempo's weights.
- **Honest computation is cheap.** It is a few hundred archive reads and some arithmetic, so copying saves little.
- **Copying cannot distort miner rewards.** All honest validators compute identical weights, so a copier who lags one tempo submits nearly the same vector. With `S` built over a 14-round window, weights change slowly.

Honest statement: weight copying is not fully preventable here. It cannot change what miners earn, and it earns the copier only what an honest validator would earn anyway, minus the staleness.

### 5.4 Colluding miners

- **Sharing information.** This is ensembling. The colluders submit similar payloads, get pooled into one component and earn one share.
- **Colluding to move a target.** See section 5.9.
- **Colluding with a validator.** A validator cannot favour a miner without departing from the deterministic weights. Yuma consensus clips weights above the stake-weighted consensus, so a deviating validator loses bonds and dividends.

### 5.5 A lazy miner submitting the baseline

B1 is public, so a miner who submits it has `S` of about 0. That fails `S > max(S_MIN, SE)`, and the miner gets weight 0. Submitting B2 (the lagged consensus) fails in the same way, because the baseline is whichever of B1 and B2 was stronger. Adding small noise makes things worse, because a proper score penalises noise in expectation.

### 5.6 Withholding a reveal to grief

There is no reveal to withhold. drand and the chain open every sealed field automatically, and validators decrypt locally. Other griefing attempts and their limits:

- **Undecryptable or oversized fields.** Rejected per miner by checks S3 and S5 and the parse step.
- **Spamming commitments.** Limited by `MaxSpace` (3,100 bytes per epoch window per hotkey), and only affects the spammer's own slot.
- **Committing round `r + 1` early to wipe round `r`.** Hurts only the miner who does it.

### 5.7 Stale or late submissions

- A commitment made after `C_r` is not in the `C_r` snapshot.
- A commitment left over from an earlier round fails S2 (block range) and V1 (embedded round).
- A forecast for the wrong round cannot pass V1, and the round number is inside the AES-GCM-authenticated plaintext.

### 5.8 Validators disagreeing

Every input to the score is public and pinned:

- host commitments at block `C_r`;
- host timestamps;
- source state at fixed blocks, finalized plus 32;
- drand round signatures, whose correctness the AES-GCM authentication enforces;
- the registry, whose hash is on chain.

The formulas use a fixed ordering and plain double arithmetic. Two honest validators with archive access therefore produce bit-identical `S` and identical u16 weights.

**Version control.** The owner sets `weights_version = SPEC_VERSION`, and the chain rejects weights carrying an older `version_key`, so a validator running stale scoring code cannot set weights.

**Audit trail.** Each validator also commits `Sha256(score_table_r)` as a plaintext field on the subnet, using about 100 bytes of its `MaxSpace` window. Anyone can check that the validators agree, and Preflight shows it.

### 5.9 Manipulating the target itself

This is the most serious attack class, because the ground truth is the very network that miners participate in.

**Who can move what:**

| Target | How a miner could move it | Cost to move it |
|---|---|---|
| burn | Register hotkeys on subnet `s`. Each registration multiplies the burn by 1.26, which then decays with a 360-block half-life | the burn paid on every registration (TAO, sunk) |
| prune of UID `u` | On a full subnet, register new UIDs until `u` is the lowest non-immune UID and gets replaced; or, as the owner of `u`, let it go idle | burns, or the forgone earnings of `u` |
| pay per seat | Re-weight as a validator on `s`; deregister or flood seats; buy or sell alpha to move the price | stake needed for validator influence; AMM slippage; burns |

**Defence 1: a mechanical bound on the payoff.** One instance of family `k` can change `S_i` by at most:

```
dS_max(k) = omega_k * L_max(k) / sum_{n in R_k} L_{b,n} = omega_k * L_max(k) / (n_k * Lbar_b(k))
```

`L_max` is bounded. For Brier it is 1. For quantile families, the clip on `SS` bounds it. The softmax slope is at most `BETA / 4`, and the instance stays in the window for `W` rounds. So the extra emission from perfectly controlling one instance is at most:

```
Gain(k) <= W * E_round * (BETA / 4) * dS_max(k)
```

`E_round` is the miner emission per round in TAO.

**The admission rule** (A3) requires:

```
C_manip(k) >= KAPPA * Gain(k),   KAPPA = 3
```

`C_manip(k)` is the cheapest way to force one instance's outcome. It is evaluated per family in the registry, and per instance at `O_r` for prune and burn families, using that subnet's live burn. Instances that fail are dropped from the round deterministically. The rule tightens on its own as emission grows. On testnet, `E_round` is worthless, so the rule is calibrated for mainnet.

**Defence 2: targets shaped to resist manipulation.**

- **Burn is a 24-sample time average over a day, not a point value.** The half-life is 360 blocks and the window is 7,200 blocks, so raising the average by a factor `x` means registering repeatedly throughout the day. A single spike just before `T` is not enough.
- **Pay per seat is a median over UIDs.** It moves only if many seats move.
- **Instance-level prune targets are drawn only from subnets whose burn passes the A3 bound.**
- **The Brier score limits the gain on likely events.** The UIDs that are cheapest to force out (the lowest-ranked) already have a high baseline probability, so forcing the event gains at most about `(1 - b)^2`.

**Defence 3: voiding instances.**

- **The host netuid is never a target.** Its own burn and prunes are trivially moved by its participants.
- **Detection.** An instance is voided for every miner if, during `(t_C(r), T]`, a hotkey registered on subnet `s` has the same owner coldkey as a miner on the host subnet. The check reads `NeuronRegistered` events and the `Owner` storage map.
- **Honest caveat.** Fresh coldkeys evade detection, so Defence 3 is a tripwire. Defences 1 and 2 carry the guarantee.

**Is forecasting something you can affect exploitable at all?** Only when the payoff from moving the outcome is larger than the cost of moving it. Defence 1 makes that comparison explicit and enforces it per family and per instance. The remaining exposure is the gap between the bound's assumptions and reality, such as `C_manip` estimates and correlated instances. Section 8 lists it.

---

## 6. Algorithms

### 6.1 Validator (pseudocode)

```python
SPEC_VERSION = 1

def validator_loop():
    registry = load_registry(); assert sha256(registry) == owner_commitment_hash(host, block="latest")
    while True:
        r_done = latest_round_with_cutoff_finalized(host)        # C_r <= finalized_head
        for r in unprocessed_rounds(up_to=r_done):
            snap = host.query_map(Commitments.CommitmentOf, [NETUID], block=C(r))
            uids = host.metagraph(NETUID, block=C(r))
            tC   = host.timestamp(C(r))
            store.sealed[r] = admissible(snap, uids, tC, r)      # checks S1..S6 (3.2)

        for r, sealed in store.sealed_not_decrypted():
            for hk, field in sealed.items():
                if timelock.current_round() < field.reveal_round: continue
                env = scale_compact(len(field.encrypted)) + field.encrypted + u64le(field.reveal_round)
                try:    P = parse(timelock.decrypt(env))         # 3.3, 3.4
                except: P = ABSTAIN_ALL
                store.forecasts[r][hk] = P if (P.round == r and P.bind == bind(hk, r)) else ABSTAIN_ALL

        for inst in store.instances_resolvable(source):          # T + 32 finalized on source
            inst.y = registry.quantity(inst, source, block=inst.T)  # pure chain read
            inst.baselines = (B1(inst, source), B2(inst, store.forecasts))
            store.resolved.add(inst)

        S, SE, cov, n = skill_window(store.resolved, store.forecasts, W=14)  # 4.3 to 4.5
        eligible = pool(gate(S, SE, cov, n), coldkeys(host), near_dupes(store.forecasts))  # 4.6, 4.7
        w = softmax_weights(S, eligible, BETA) or {owner_uid: 1.0}           # 4.8

        host.commit_plain(Sha256(score_table))                   # audit trail, 5.8
        if tempo_boundary_reached():                             # once per tempo, under the rate limit
            host.execute(bt.SetWeights(NETUID, uids=sorted(w), weights=[w[u] for u in sorted(w)],
                                       version_key=SPEC_VERSION), wallet)   # auto timelocked commit-reveal
        sleep_until_next_block_batch()
```

**State.** It is all rebuildable from the chain. The local store is only a cache, so a validator that restarts re-derives everything from archive reads.

**Cost.** Per round, the validator does about one `query_map`, a few hundred source reads, one drand fetch per distinct reveal round, and one weight transaction per tempo.

### 6.2 Reference miners

**Baseline miner (ships in the repo; expected weight 0).** It computes B1 exactly as validators do and commits it. Its purposes are:

- an end-to-end smoke test (commit, seal, reveal, score);
- a floor that every real model must beat;
- proof that copying the baseline does not pay.

**Better model (ships as `miner/models/gbm.py`).**

- **Features at `t_C`, per instance, from source chain history and Preflight's free API:**
  - recent log changes over 1, 3 and 7 days;
  - registration rate and burn trajectory;
  - number of immune UIDs and when their immunity ends;
  - churn in validator weights, measured as the L1 change of the weight matrix;
  - subnet TAO flows and alpha price momentum;
  - Preflight's projected next epoch;
  - the instance's pruning-score rank and its gap to the next rank;
  - days since the owner last changed hyperparameters;
  - an optional off-chain signal: commits to the subnet's GitHub repo in the last 7 days.
- **Continuous targets.**
  - One gradient-boosted quantile regressor per level `tau` (LightGBM objective `quantile`) on `g(y_T) - g(y_C)`.
  - Split-conformal recalibration of each level on the trailing 30 days of residuals, so the empirical coverage matches `tau`.
  - Rearrangement, so the quantiles come out monotone.
- **Binary targets.** Logistic regression on the same features, then isotonic calibration on the trailing 60 days.
- **Expected edge.** It comes from the features that persistence ignores: momentum, the registration pipeline, immunity expiry and validator churn. The backtest reports the measured skill. This document does not claim a number before the backtest has run.

---

## 7. Hyperparameters and protocol constants

### 7.1 Chain hyperparameters (set by the owner)

| Name | Testnet | Mainnet | Why |
|---|---|---|---|
| `tempo` | 360 (default) | 360 | one weight update per about 72 min is plenty, because scores move daily |
| `commit_reveal_weights_enabled` | true (default) | true | defence against weight copying, 5.3 |
| `commit_reveal_period` | 1 (default) | 1 | one tempo of staleness for copiers |
| `immunity_period` | 36,000 (about 5 days at 12 s) | 57,600 (8 days) | covers the burn-in in 4.6. The maximum is **UNVERIFIED**, so the runbook dry-runs it first |
| `weights_version` | 1 | `SPEC_VERSION` | rejects stale validators, 5.8 |
| `min_burn` | default | raised after launch | price per sybil seat, 5.2 |
| `max_allowed_uids` | default | default | |
| `weights_rate_limit` | 100 (default) | 100 | fewer blocks than a tempo |
| `activity_cutoff` | 5,000 (default) | 5,000 | validators set weights every tempo |

### 7.2 Protocol constants (in the registry, hashed on chain)

| Constant | Production | Testnet demo |
|---|---|---|
| `DELTA` (round length) | 7,200 blocks | 1,800 blocks |
| `E` (embargo) | `DELTA` in seconds | `DELTA` in seconds |
| horizons | 1 d, 7 d | 1 d, 3 d |
| `K`, quantile levels | 5; 0.05, 0.25, 0.5, 0.75, 0.95 | same |
| `W` (window) | 14 rounds | 14 rounds |
| `N_MIN`, `S_MIN`, `Z` | 5, 0.005, 1.0 | 3, 0.005, 1.0 |
| `BETA` | 20 (backtest tunes it) | 20 |
| `KAPPA` | 3 | 3 |
| payload cap | 960 inner bytes | same |

---

## 8. Economics beyond emissions

### 8.1 What is sold

The product is a calibrated, continuously scored forecast of Bittensor network economics, delivered through channels Preflight already runs:

- the site;
- the `/v1` API, where `/v1/economics/{network}/{netuid}`, the "should I mine here" endpoint, gains forecast fields;
- the MCP server for agents;
- the Telegram alert bot, for alerts like "your UID's 7-day prune probability crossed 40%".

The public track record (skill per family, per round, verifiable from the chain) is the trust mechanism. It is also the marketing.

### 8.2 Who pays, and why

| Customer | Question | What a forecast is worth to them |
|---|---|---|
| Miners and mining operators | where to mine next week; whether a UID survives | avoided burns on subnets that will not pay, and timing registrations |
| Stakers and funds | the expected yield path per subnet | capital allocation across 100+ subnets |
| Validators | weight churn and emission shifts | where to run, and the risk to dividends |
| Subnet owners | how burn and registrations respond to hyperparameter changes | planning burn and immunity |
| Integrators and agents | machine-readable "should I" answers | already calling Preflight: one outside integration has made about 2,000 calls to the economics endpoint since 9 November 2026 |

### 8.3 Tiers (pricing is a hypothesis to test, not a result)

| Tier | Price | Includes |
|---|---|---|
| Free | 0 | the median forecast for the top 10 subnets, delayed one round; the public skill leaderboard |
| Pro | $29 per month, or paid in TAO | every subnet and family, full quantiles at reveal time, Telegram alerts |
| Fund / API | $299+ per month | bulk API, historical archive of forecasts and outcomes, webhooks, SLA |

### 8.4 Where revenue goes

- **50% buys host-subnet alpha and burns it.** The purchase and the burn are both on chain (`btcli stake burn` is a verified command). This raises the alpha price, and with it the TAO value of miner emission, so better forecasts produce more revenue, which pays miners more. This is the loop that does not depend on emission alone.
- **50% funds operations**: archive node, drand relay redundancy, hosting.
- **When no miner beats the baseline, the owner burns the miner share** (section 4.8). Emission is spent only on measured skill.

### 8.5 Cost structure

- **Miners:** one transaction per round, about 1 KB of commitment, and their own compute. No servers.
- **Validators:** archive reads and one weight transaction per tempo.

This is about as cheap as a subnet can be to run, so most emission goes to forecasting skill rather than infrastructure.

### 8.6 Go-to-market roadmap

| When | Milestone |
|---|---|
| 15 Dec to 12 Jan | Testnet subnet live; reference miners; 2 independent validators; a Forecast tab and `/v1/forecast` reading the testnet ensemble; hackathon submission |
| Jan to Feb 2027 | Public testnet season: invite Preflight users and the existing integrator; publish the weekly skill leaderboard; tune `BETA` and the families on real data |
| Mar 2027 | Mainnet registration (τ258 today, so fund it from the treasury or a crowdloan; the SDK has `crowdloan` and `leasing` intents, details **UNVERIFIED**); same registry; owner validator plus at least 2 external ones |
| Q2 2027 | Paid tiers; Telegram prune-risk alerts as the first paid feature; MCP tools for agent builders |
| H2 2027 | Families beyond Bittensor-internal quantities only where ground truth stays public and unforgeable (for example, on-chain DeFi rates), each re-checked against A1 to A5 |

---

## 9. Two-week build plan (one developer)

| Days | Deliverable |
|---|---|
| 1 to 2 | Registry schema, hash commitment, source-chain quantity readers (reusing Preflight's `core/chain` readers), timestamp-to-block resolution |
| 3 to 4 | Payload codec and binding tag; reference baseline miner with seal and commit; unit tests for the codec and the envelope rebuild |
| 5 to 7 | Validator: snapshot, checks S1 to S6, decryption, V1 and V2, baselines B1 and B2, losses, window, gate, pooling, softmax; property tests for determinism (shuffled input order gives identical weights) |
| 8 to 9 | `SetWeights` integration, score-hash commitment, local end-to-end run on `preflight local up` (localnet, fast blocks) |
| 10 to 11 | Testnet deployment (docs/TESTNET.md); 3 miners (baseline, GBM, a deliberate copier) and 2 validators running |
| 12 to 14 | Preflight Forecast tab and API, the leaderboard, a demo showing the copier and the baseline miner at weight 0, and the write-up |

---

## 10. Open risks, stated honestly

1. **Small, correlated universe.** There is a bounded set of subnets and only a few families. Instances within a round are correlated (one market-wide TAO move hits every pay target at once), so the effective sample size is smaller than the count. That weakens the luck and sybil defence in 5.2. Mitigation: a long window, the significance gate, and backtested effective sample sizes.
2. **Strong persistence.** On calm targets, every miner's skill may sit near 0. Emission then gets burned (section 4.8). That is correct, but it is unattractive to miners. The backtest must show residual uncertainty (A1) before a family ships.
3. **Residual lag-copying** (5.1). Copying the best lagged miner can earn a little on slow targets. A longer embargo reduces this but delays the product.
4. **The manipulation bound depends on its inputs** (5.9). `C_manip` is an estimate, and a determined, well-funded actor who values something besides emission (for example, a position in alpha) is outside the model.
5. **Tournament payouts are not strictly proper** (4.8). A moderate `BETA` and long windows limit the gain from exaggeration, but do not remove it.
6. **External dependencies.** drand availability (verifiable, but if it is unavailable, scoring is delayed until it returns); archive-node availability for historical reads; the 1,024-byte timelock cap (**UNVERIFIED**); the maximum `immunity_period` (**UNVERIFIED**).
7. **Owner centralisation.** The owner chooses the targets. Mitigations: the registry hash is on chain, changes take effect two rounds later, and the A1 to A5 criteria are public. Choosing targets is still not decentralised.
8. **Reflexivity.** Published forecasts can change behaviour. If miners leave a subnet forecast to pay little, it pays more. The score still uses the realised truth, but forecasts of reflexive quantities are harder, and miners have to model that feedback too.
9. **Runtime upgrades.** Chain changes (for example, to burn mechanics) can break a family's continuity. The registry is versioned, and a family is retired when its semantics change.
10. **Testnet economics are not mainnet economics.** Testnet emission is worthless, so the hackathon shows that the mechanism works, not that the incentives hold. The manipulation and sybil bounds only bind once emission has value.
11. **Demand is unproven at the price points.** About 2,000 API calls from one integration is a signal of use, not of revenue.
