"""Run Preflight Forecast end to end with no chain: real miners and a real validator,
a fake host chain and drand beacon, and mainnet state replayed from the backtest cache
(the backtest's panels, or a synthetic world when they are absent).

    uv run python scripts/simulate.py                 # backtest/data panels if present
    uv run python scripts/simulate.py --synthetic     # seeded synthetic world
"""

from __future__ import annotations

import argparse
import logging
import sys
import time
from pathlib import Path

from forecast.sim.run import SimResult, run
from forecast.validator import format_table

ROOT = Path(__file__).resolve().parent.parent


def summary(result: SimResult) -> list[str]:
    labels = result.labels()
    lines = [
        f"source:   {result.source}",
        f"rounds:   {result.rounds[0]} to {result.rounds[1]} (testnet schedule: DELTA 1,800 blocks, window 28 rounds = 7 days, BETA 15)",
        f"registry: {'hash matches the owner commitment' if result.registry_check is None else result.registry_check}",
        "",
        "what the validator saw at each cutoff (rounds per outcome):",
    ]
    for actor in result.actors[2:]:
        counts = result.outcomes.get(actor.hotkey, {})
        shown = ", ".join(f"{status} x{n}" for status, n in sorted(counts.items())) or "nothing committed"
        lines.append(f"  {actor.name:<12} {actor.role:<26} {shown}")
    non_miners = frozenset(a.uid for a in result.actors[:2])
    lines += ["", *format_table(result.table, labels, hide=non_miners)]
    lines.append("(owner uid 0 and validator uid 1 never commit; their rows are hidden)")
    rows = {m.uid: m for m in result.table.miners}
    lines += ["", "skill per family (ratio of summed losses against the baseline):"]
    for actor in result.actors[2:]:
        row = rows[actor.uid]
        shown = "  ".join(f"{family} {skill:+.3f}" for family, skill in row.family_skill.items())
        lines.append(f"  {actor.name:<12} {shown}")
    lines.append(f"weights set {result.weights_set} times through the host (commit-reveal on)")
    same = result.replay_sha256 == result.table.sha256
    lines.append(
        "a second validator replaying from an empty store got the "
        + ("same table, bit for bit" if same else f"DIFFERENT table {result.replay_sha256}")
    )
    return lines


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--data", type=Path, default=ROOT / "backtest" / "data")
    parser.add_argument("--registry", type=Path, default=ROOT / "registry" / "testnet.json")
    parser.add_argument("--synthetic", action="store_true", help="ignore the cache, use a synthetic world")
    parser.add_argument("--rounds", type=int, default=None, help="stop after this many rounds")
    parser.add_argument(
        "--no-skill",
        action="store_true",
        help="drop the model miner and its copiers, to show the owner burning the emission",
    )
    parser.add_argument("-v", "--verbose", action="store_true", help="log every miner and round")
    args = parser.parse_args()
    logging.basicConfig(
        level=logging.INFO if args.verbose else logging.WARNING,
        format="%(levelname)s %(name)s: %(message)s",
    )
    started = time.monotonic()
    result = run(
        registry_path=args.registry,
        data_dir=args.data,
        synthetic=args.synthetic,
        max_rounds=args.rounds,
        no_skill=args.no_skill,
        progress=(lambda line: print(line, file=sys.stderr)) if args.verbose else None,
    )
    print("\n".join(summary(result)))
    print(f"\n({time.monotonic() - started:.1f} s)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
