"""Preflight Forecast validator. Snapshots, opens, resolves, scores and sets weights.

    uv run python neurons/validator.py --netuid 123 --wallet pf-val --hotkey default
    uv run python neurons/validator.py --netuid 123 --dry-run --once

A dry run computes and prints the score table and weights without setting them (or the
score hash). It needs no wallet.

The source needs only a lite node: the validator records the source state its families
will read into its own store while that state is at the head (forecast/snapshots.py), and
resolves from there. `--no-snapshots` reads history from the source node instead, which
then has to be an archive.
"""

from __future__ import annotations

import logging
import time
from pathlib import Path

from forecast import cli
from forecast.drand import DrandTimelock
from forecast.host import BittensorHost
from forecast.snapshots import (
    DEFAULT_REACH,
    DEFAULT_WINDOW,
    HEAD_TTL_S,
    SnapshotSource,
    Snapshotter,
)
from forecast.source import connection_lost
from forecast.store import Store
from forecast.validator import Validator, ValidatorConfig, format_table

log = logging.getLogger("forecast.validator")


def main() -> int:
    parser = cli.base_parser(__doc__ or "")
    parser.add_argument("--store", type=Path, default=Path("validator.sqlite"), help="local SQLite cache")
    parser.add_argument("--weights-interval", type=int, default=360, help="blocks between weight sets")
    parser.add_argument("--backfill-rounds", type=int, default=None, help="rounds a fresh store files")
    parser.add_argument("--once", action="store_true", help="one pass, then exit")
    parser.add_argument(
        "--state-window",
        type=int,
        default=DEFAULT_WINDOW,
        help="blocks behind the source head a lite node still serves state for",
    )
    parser.add_argument(
        "--state-reach",
        type=int,
        default=DEFAULT_REACH,
        help="blocks behind the source head an exact read the snapshots lack may still ask the node for"
        " (a dropped connection or a sleeping host misses state; most public nodes keep it far longer)",
    )
    parser.add_argument(
        "--stall-minutes",
        type=float,
        default=30.0,
        help="exit (for the supervisor to relaunch) when one step hangs this long on a lost request",
    )
    parser.add_argument(
        "--no-snapshots", action="store_true", help="read history from the source node (needs an archive)"
    )
    args = parser.parse_args()
    cli.setup_logging(args.verbose)
    netuid = cli.require_netuid(parser, args.netuid)
    loaded = cli.registry(args.registry)
    wallet = cli.load_wallet(args.wallet, args.hotkey, args.wallet_path)
    if wallet is None and not args.dry_run:
        parser.error("setting weights needs a wallet; add --dry-run to only print them")

    host_client = cli.connect(args.network)
    host = BittensorHost(host_client)
    store = Store(args.store)
    source = cli.source_view(parser, args, host=host, host_client=host_client, loaded=loaded)
    recording: SnapshotSource | None = None
    if not args.no_snapshots:
        recording = SnapshotSource(
            source, store.snapshots, window=args.state_window, reach=args.state_reach, head_ttl_s=HEAD_TTL_S
        )
        source = recording
    validator = Validator(
        ValidatorConfig(
            netuid=netuid,
            loaded=loaded,
            dry_run=args.dry_run,
            weights_interval=args.weights_interval,
            backfill_rounds=args.backfill_rounds,
            hotkey=cli.hotkey_address(wallet) if wallet is not None else None,
        ),
        host=host,
        source=source,
        timelock=DrandTimelock(),
        store=store,
        wallet=wallet,
    )
    if recording is not None:
        validator.snapshotter = Snapshotter(recording, validator.families)
        log.info(
            "source snapshots in %s, state window %d blocks, exact reads up to %d blocks back",
            args.store, args.state_window, args.state_reach,
        )
    problem = validator.check_registry(host.finalized())
    if problem is not None:
        if not args.dry_run:
            log.error("refusing to score: %s", problem)
            return 2
        log.warning("%s (continuing: dry run)", problem)
    watchdog = cli.Watchdog(args.stall_minutes * 60)
    watchdog.start()
    while True:
        watchdog.beat()
        try:
            report = validator.step()
        except Exception as error:
            if not connection_lost(error):
                raise
            log.warning("chain unreachable, retrying: %s: %s", type(error).__name__, error)
        else:
            if report.table is not None and (args.dry_run or report.filed):
                for line in format_table(report.table):
                    log.info(line)
            if args.once:
                return 0
        time.sleep(args.poll_seconds)


if __name__ == "__main__":
    raise SystemExit(main())
