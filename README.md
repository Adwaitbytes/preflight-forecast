# Preflight Forecast

A Bittensor subnet where miners forecast future on-chain quantities and validators score
them against the chain once the horizon passes. A forecast is either a set of quantiles
(a subnet's per-seat miner pay, the registration burn) or a probability (whether a UID is
pruned within 7 days). Forecasts are sealed with a commitment before a cutoff block and
revealed after it, so no miner can copy another's answer.

## What is built so far

The target-agnostic foundation every mechanism design needs, in `src/forecast/`:

| Module | What it does |
| --- | --- |
| `protocol.py` | Typed models: targets, rounds, forecasts, commitments, reveals, resolutions. Invalid ones do not construct. |
| `scoring.py` | Pinball loss, CRPS from quantiles, Brier and log score, skill against a baseline, decayed rolling skill, burn-in, and skill-to-weight mappings (softmax over positive skill, or rank based). |
| `sealing.py` | Commit-reveal: canonical payload bytes, a commitment bound to hotkey and round, reveal verification, size limits. |
| `chain.py` | Read-only ground truth at a block: burn, incentive, emission, the hotkey on a UID, and whether a UID was pruned between two blocks. |

The exact targets come from the backtest in `backtest/`; the mechanism is written up in
`docs/MECHANISM.md`.

## Run the checks

Needs [uv](https://docs.astral.sh/uv/) and Python 3.13.

```sh
uv sync
uv run ruff check
uv run pyright
uv run pytest                 # unit and property tests; chain tests are skipped
uv run pytest -m chain        # reads the public archive node
```
