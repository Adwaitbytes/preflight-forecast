"""Preflight Forecast validator. Snapshots, opens, resolves, scores and sets weights.

    uv run python neurons/validator.py --netuid 123 --wallet pf-val --hotkey default
    uv run python neurons/validator.py --netuid 123 --dry-run --once

A dry run computes and prints the score table and weights without setting them (or the
score hash). It needs no wallet.
"""

from __future__ import annotations

import logging
import time
from pathlib import Path

from forecast import cli
from forecast.drand import DrandTimelock
from forecast.host import BittensorHost
from forecast.source import ChainSource
from forecast.store import Store
from forecast.validator import Validator, ValidatorConfig, format_table

log = logging.getLogger("forecast.validator")


def main() -> int:
    parser = cli.base_parser(__doc__ or "")
    parser.add_argument("--store", type=Path, default=Path("validator.sqlite"), help="local SQLite cache")
    parser.add_argument("--weights-interval", type=int, default=360, help="blocks between weight sets")
    parser.add_argument("--backfill-rounds", type=int, default=None, help="rounds a fresh store files")
    parser.add_argument("--once", action="store_true", help="one pass, then exit")
    args = parser.parse_args()
    cli.setup_logging(args.verbose)
    netuid = cli.require_netuid(parser, args.netuid)
    loaded = cli.registry(args.registry)
    wallet = cli.load_wallet(args.wallet, args.hotkey, args.wallet_path)
    if wallet is None and not args.dry_run:
        parser.error("setting weights needs a wallet; add --dry-run to only print them")

    host_client = cli.connect(args.network)
    source_client = host_client if args.source == args.network else cli.connect(args.source)
    host = BittensorHost(host_client)
    validator = Validator(
        ValidatorConfig(
            netuid=netuid,
            loaded=loaded,
            dry_run=args.dry_run,
            weights_interval=args.weights_interval,
            backfill_rounds=args.backfill_rounds,
        ),
        host=host,
        source=ChainSource(source_client, cache_path=args.source_cache),
        timelock=DrandTimelock(),
        store=Store(args.store),
        wallet=wallet,
    )
    problem = validator.check_registry(host.finalized())
    if problem is not None:
        if not args.dry_run:
            log.error("refusing to score: %s", problem)
            return 2
        log.warning("%s (continuing: dry run)", problem)
    while True:
        try:
            report = validator.step()
        except (ConnectionError, TimeoutError, OSError) as error:
            log.warning("chain unreachable, retrying: %s", error)
        else:
            if report.table is not None and (args.dry_run or report.filed):
                for line in format_table(report.table):
                    log.info(line)
            if args.once:
                return 0
        time.sleep(args.poll_seconds)


if __name__ == "__main__":
    raise SystemExit(main())
