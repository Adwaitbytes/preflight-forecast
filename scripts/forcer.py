"""Does forcing prunes pay? The simulator with a forcer, with and without admission.

    uv run python scripts/forcer.py [--per-day 1.0] [--rounds N]

The honest model miner of scripts/simulate.py turns forcer: for every prune instance it
forecasts, it registers fresh keys right after the cutoff to push the UID out (on the
replayed mainnet panel), pays the escalating burn, and forecasts 1.0. Four runs on the
same data: admission off and on (section 5.9, at `--per-day` TAO of host miner emission),
each with the miner forcing and with the same miner honest. The attack's profit is what
forcing added to the miner's emission, minus the burns it paid.
"""

from __future__ import annotations

import argparse
import logging
import time
from pathlib import Path

from forecast.sim.run import run

ROOT = Path(__file__).resolve().parent.parent
ROUNDS_PER_DAY = 4  # the testnet schedule: DELTA 1,800 blocks


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--data", type=Path, default=ROOT / "backtest" / "data")
    parser.add_argument("--registry", type=Path, default=ROOT / "registry" / "testnet.json")
    parser.add_argument("--per-day", type=float, default=1.0, help="host miner emission, TAO per day")
    parser.add_argument("--rounds", type=int, default=None)
    parser.add_argument(
        "--actor", choices=("model", "persistence"), default="model",
        help="who forces: the honest model, or the baseline copier with no skill",
    )
    args = parser.parse_args()
    logging.basicConfig(level=logging.WARNING)
    e_round = args.per_day / ROUNDS_PER_DAY
    print(f"forcer: {args.actor}; host miner emission {args.per_day:g} TAO/day ({e_round:g} per round); registry {args.registry.name}")
    print()
    print("| Admission | prune instances filed | forced | burns paid (TAO) | miner emission forcing (TAO) | same miner honest (TAO) | attack profit (TAO) |")
    print("|---|---|---|---|---|---|---|")
    for admission in (False, True):
        started = time.monotonic()
        results = {
            force: run(
                registry_path=args.registry, data_dir=args.data, max_rounds=args.rounds,
                forcer=force, e_round_tao=e_round, admission=admission, forcer_actor=args.actor,
            )
            for force in (True, False)
        }
        forcing, honest = results[True], results[False]
        ledger = forcing.ledger
        assert ledger is not None
        earned_forcing = forcing.earned_tao.get(args.actor, 0.0)
        earned_honest = honest.earned_tao.get(args.actor, 0.0)
        profit = earned_forcing - earned_honest - ledger.burned_tao
        print(
            f"| {'on' if admission else 'off'} | {forcing.admitted} | {ledger.forced} | {ledger.burned_tao:.4f} |"
            f" {earned_forcing:.3f} | {earned_honest:.3f} | {profit:+.3f} |",
            flush=True,
        )
        logging.getLogger("forcer").warning("admission %s took %.0f s", admission, time.monotonic() - started)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
