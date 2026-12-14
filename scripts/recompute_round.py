"""Rebuild a round's score table from public chain data plus a snapshot set.

    uv run python scripts/recompute_round.py 42 --snapshots run/validator.sqlite \\
        --network test --netuid 123 --registry run/registry.json

The snapshot set is the `source_snapshots` table of a validator's store (or a copy of it).
Nothing else in that file is used except, as defaults, its first filed round and the hash
it stored for the round, to compare against. The host side (uids, coldkeys, owner and
commitments at every cutoff) is read from the host chain, and sealed forecasts are opened
through drand, so the hash printed here is independent of the validator that made the set.
It exits 1 when the hash differs from the one expected.
"""

from __future__ import annotations

import argparse
import logging
import sqlite3
import sys
from pathlib import Path

from forecast import cli
from forecast.drand import DrandTimelock
from forecast.host import BittensorHost, round_field, sha256_field
from forecast.recompute import recompute_round
from forecast.snapshots import SnapshotSet

log = logging.getLogger("forecast.recompute")


def stored(path: Path, round_id: int) -> tuple[int | None, str | None]:
    """The first filed round and the stored hash of `round_id`, when `path` is a store."""
    db = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        tables = {str(r[0]) for r in db.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        first = db.execute("SELECT MIN(round_id) FROM rounds").fetchone()[0] if "rounds" in tables else None
        row = (
            db.execute("SELECT sha256 FROM round_scores WHERE round_id = ?", (round_id,)).fetchone()
            if "round_scores" in tables
            else None
        )
    finally:
        db.close()
    return (None if first is None else int(first)), (None if row is None else str(row[0]))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("round", type=int, help="the round whose score table to rebuild")
    parser.add_argument("--snapshots", type=Path, default=Path("validator.sqlite"), help="file holding the snapshot set")
    parser.add_argument("--first-round", type=int, default=None, help="first round the set's validator filed")
    parser.add_argument("--network", default="test", help="host chain: test, finney, local or a ws(s):// URL")
    parser.add_argument("--netuid", type=int, required=True)
    parser.add_argument("--registry", type=Path, default=cli.DEFAULT_REGISTRY)
    parser.add_argument("--expect", default=None, help="the hash to compare with (default: the stored one)")
    parser.add_argument("-v", "--verbose", action="store_true")
    args = parser.parse_args()
    cli.setup_logging(args.verbose)
    if not args.snapshots.is_file():
        parser.error(f"no snapshot set at {args.snapshots}")

    first, saved = stored(args.snapshots, args.round)
    first_round = args.first_round if args.first_round is not None else first
    if first_round is None:
        parser.error("the snapshot file has no rounds table: pass --first-round")
    expected = args.expect or saved

    host = BittensorHost(cli.connect(args.network))
    result = recompute_round(
        cli.registry(args.registry),
        args.netuid,
        host=host,
        snapshots=SnapshotSet.load(str(args.snapshots)),
        timelock=DrandTimelock(),
        round_id=args.round,
        first_round=first_round,
    )
    print(f"round {result.round_id}: replayed rounds {first_round}..{args.round}, {result.instances} instances")
    print(f"score table sha256 {result.sha256}")
    head = host.finalized()
    for raw in host.commitments(args.netuid, head):
        if round_field(raw.fields) == args.round:
            onchain = sha256_field(raw.fields)
            mark = "match" if onchain == result.sha256 else "DIFFERS"
            print(f"on chain: {raw.hotkey} committed {onchain} for round {args.round} ({mark})")
    if expected is None:
        return 0
    if expected.removeprefix("0x").lower() != result.sha256:
        print(f"MISMATCH: expected {expected}", file=sys.stderr)
        return 1
    print("matches the expected hash")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
