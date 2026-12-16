# Run a miner on testnet netuid 726 in 15 minutes

Preflight Forecast pays miners to forecast which Bittensor UIDs get pruned next. On testnet it runs as **netuid 726**. A miner needs no GPU, no open port and no axon: once an hour it builds a forecast, seals it with drand timelock encryption and posts it as one on-chain commitment. A laptop is enough.

Questions or stuck? Email Adwait Keshari at adwaitkeshari288@gmail.com, or open an issue on [the repo](https://github.com/Adwaitbytes/preflight-forecast/issues).

## 1. Install

You need [uv](https://docs.astral.sh/uv/) (it fetches Python 3.13 for you).

```sh
curl -LsSf https://astral.sh/uv/install.sh | sh     # skip if you already have uv
git clone https://github.com/Adwaitbytes/preflight-forecast
cd preflight-forecast
uv sync
```

`uv sync` also installs `btcli` (bittensor 11.3), so every command below runs as `uv run btcli ...` from inside the repo.

## 2. Create a testnet wallet

```sh
uv run btcli wallet create -w my-miner -H default
```

It prints a mnemonic for the coldkey. **Write it on paper and keep it offline.** Never paste it into chat, a doc or a commit. Testnet TAO has no value, but it is a good habit, and anyone with the mnemonic controls the key.

Get your coldkey address, which you need for the next step:

```sh
uv run btcli wallet list
```

## 3. Get testnet TAO

There is no self-serve faucet. Two ways:

- Ask in the testnet channel of the Bittensor Discord, with your coldkey address.
- Ask Adwait (adwaitkeshari288@gmail.com). A small amount is plenty.

Check it arrived:

```sh
uv run btcli -n test wallet balance -w my-miner
```

## 4. Check the registration burn

```sh
uv run btcli -n test subnets burn-cost 726
```

On 16 December 2026 it read **τ0.0005**. Each registration raises the burn (it multiplies by about 1.26 and then decays), so read it again just before you register.

## 5. Register on netuid 726

```sh
uv run btcli -n test subnets register --netuid 726 -w my-miner -H default
uv run btcli -n test subnets metagraph 726      # find your hotkey and note your UID
```

## 6. Run the miner

From the repo root:

```sh
uv run python neurons/miner.py \
  --network test --source finney --netuid 726 \
  --registry registry/testnet_726.json \
  --wallet my-miner --hotkey default \
  --strategy trend \
  --lead-blocks 150 \
  --source-cache miner.sqlite
```

What each flag does:

| Flag | Meaning |
|---|---|
| `--network test` | The host chain, where commitments live (testnet) |
| `--source finney` | The chain being forecast: mainnet, read through the public lite entrypoint. No archive node needed |
| `--netuid 726` | The subnet |
| `--registry registry/testnet_726.json` | The exact registry the subnet runs. Its SHA-256 (`fc7bc8cf...c3fce8`) is committed on chain by the owner, and every payload is bound to it, so it must be this file. `registry/testnet_demo.json` is the template it was made from (round genesis 0), and a payload bound to it would not count |
| `--wallet`, `--hotkey` | Your wallet and hotkey names |
| `--strategy trend` | The reference model: logistic prune risk on chain features. `persistence` just submits the baseline and earns nothing |
| `--lead-blocks 150` | Commit 150 blocks (about 30 minutes) before each cutoff. The default is 25; the miners the subnet runs itself use 150 to leave time for the first build |
| `--source-cache miner.sqlite` | Where the miner keeps its read cache and the mainnet state it records for later features |

Check the hash you are about to use matches the chain:

```sh
shasum -a 256 registry/testnet_726.json     # fc7bc8cfbc420cd96dcefa26afa58829e603936fad823eb605fa0557a5c3fce8
```

To see what it would send without sending anything, add `--dry-run`. Keep the real miner running in `tmux`, `screen` or under `nohup`; it only needs a network connection.

**Two things to expect.**

- **Rounds are 300 blocks, about an hour.** A miner started more than 200 blocks into a round cannot read that round's question from a lite node, so it logs that and commits from the next one.
- **The first day and a half is a warm-up.** Until the miner has recorded a day of mainnet state, its history features are neutral and it sends the chain's own pruning rule. It still commits every round. Then the model starts fitting on what it recorded.

## 7. Check it committed

Look for this line in the miner log, once per round:

```
INFO forecast.miner: committed round 15 at head 8673449: Success
```

You can also see your sealed commitment on chain:

```sh
uv run btcli -n test query commitments --netuid 726
```

Your row shows `status: sealed` with a `reveals_at` time about one round after the cutoff. Nobody, including the validator, can read it before then.

## 8. See your score

Testnet forecasts use a 12-hour horizon, so the first scores land about 12 hours after your first commit. To be eligible for weight a miner needs at least 3 scored rounds, coverage of at least 0.8, and skill above the baseline by more than its standard error. Skill is averaged over a window of 24 rounds.

- **Incentive on chain.** This is the same read `scripts/testnet_deploy.py status` does for the subnet's own neurons:

  ```sh
  uv run btcli -n test subnets metagraph 726
  ```

  Look at the incentive column for your UID. While no miner beats the baseline, all weight goes to the owner UID, which burns it. That is expected, not a bug.

- **Public board.** [adwaitbytes.github.io/preflight-forecast/board](https://adwaitbytes.github.io/preflight-forecast/board/) shows the skill leaderboard, consensus prune odds and per-round score hashes. Today it is built from the localnet run; it is rebuilt from the testnet validator's store with `scripts/board.py`.

## 9. Write a better strategy

The reference model is deliberately light, and the backtest says there is a lot of room above it: on 41 days of mainnet, gradient boosting reached 7-day Brier skill +0.41 where the chain's own rule got +0.16 ([backtest/REPORT.md](../backtest/REPORT.md)).

- **[`src/forecast/strategies.py`](../src/forecast/strategies.py)** holds the strategies. A strategy is any object with a `name` and a `forecast(family, view, instance, now)` method that returns a forecast slot, or `None` to abstain. `Persistence` is the simplest example; `Trend` is the reference model. Add yours to the `STRATEGIES` dict and pass `--strategy <name>`.
- **[`src/forecast/prune_model.py`](../src/forecast/prune_model.py)** builds the prune-risk features (position in the pruning order, recent registrations, the chain rule, UIDs leaving immunity, incentive and its change, age, staleness, burn, fill) and fits a pure-Python logistic regression. New features or a stronger model go here.
- Test it offline first: `uv run python scripts/simulate.py` replays mainnet state through the real miner and validator code and prints each miner's skill.

Scoring is proper (Brier for probabilities, pinball for burn quantiles), so the best play is always to report what you actually believe. Abstaining scores twice the baseline loss, so cover every slot. The full rules are in [MECHANISM.md](MECHANISM.md).
