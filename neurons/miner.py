"""Preflight Forecast miner. Forecasts, seals and commits once per round; no axon.

    uv run python neurons/miner.py --netuid 123 --wallet pf-miner --hotkey default --strategy trend
    uv run python neurons/miner.py --netuid 123 --hotkey-ss58 5F... --dry-run
    uv run python neurons/miner.py --netuid 123 --wallet pf-copier --strategy lag-copy --copy-hotkey 5F...
    uv run python neurons/miner.py --netuid 123 --wallet pf-lazy --strategy lazy

`lag-copy` and `lazy` are deliberate bad miners for demos and the localnet run: the first
copies another miner's opened forecasts, the second sends today's value as every
quantile and abstains on prune risk.

A dry run builds and seals the current round's payload, prints it, and exits without
submitting anything. It needs no wallet, only the hotkey address the payload binds to.

The source needs only a lite node (`--source finney`, the default). The miner records the
source state its features read later into `--snapshots` while that state is near the head,
and reads history from there; a block it never recorded is served from the nearest
recorded one up to `--snapshot-tolerance` blocks older. Until the set holds a day, the
history features are neutral (a 1-day incentive change of 0, the chain's own prune rule,
the burn on hand), so a fresh miner is weaker for its first day and a half (one day plus
the 12-hour horizon) but still commits every round. `--seed-snapshots` copies another
snapshot set in at start (a validator's store holds the same grid). `--source archive`
also reads the public archive for blocks still missing, and stops asking it for ten
minutes after any refusal.
"""

from __future__ import annotations

import argparse
import logging
import os
import sqlite3
import time
from pathlib import Path
from typing import Any

from forecast import cli
from forecast.drand import DrandTimelock
from forecast.host import BittensorHost, HostChain
from forecast.miner import Miner, MinerConfig, miner_snapshotter
from forecast.registry import LoadedRegistry
from forecast.sim.actors import PointGuess
from forecast.snapshots import (
    DEFAULT_REACH,
    DEFAULT_WINDOW,
    HEAD_TTL_S,
    SnapshotSet,
    SnapshotSource,
    Snapshotter,
)
from forecast.source import ChainSource, SourceView, connection_lost
from forecast.strategies import STRATEGIES, LagCopy, Strategy, build_strategy
from forecast.targets import TargetFamily, build_families
from forecast.targets.base import SNAPSHOT_GRID

log = logging.getLogger("forecast.miner")


def main() -> int:
    parser = cli.base_parser(__doc__ or "")
    parser.add_argument("--strategy", choices=[*sorted(STRATEGIES), "lag-copy", "lazy"], default="trend")
    parser.add_argument(
        "--copy-hotkey",
        default=None,
        help="lag-copy only: the miner whose opened forecasts to copy (a deliberate copier, for the demo)",
    )
    parser.add_argument("--hotkey-ss58", default=None, help="hotkey address, for a dry run without a wallet")
    parser.add_argument("--lead-blocks", type=int, default=25, help="commit this close to the cutoff")
    parser.add_argument(
        "--snapshots",
        type=Path,
        default=None,
        help="SQLite file of recorded source state (default: the --source-cache file)",
    )
    parser.add_argument(
        "--seed-snapshots",
        type=Path,
        default=None,
        help="copy this snapshot set (a validator store, say) into --snapshots at start; opened read only",
    )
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
        "--snapshot-tolerance",
        type=int,
        default=SNAPSHOT_GRID,
        help="serve an unrecorded older block from the nearest recorded one at most this many blocks before it",
    )
    parser.add_argument(
        "--stall-minutes",
        type=float,
        default=10.0,
        help="exit (for the supervisor to relaunch) when one step hangs this long on a lost request",
    )
    # A miner is lite by default: finney plus its own snapshots (the shared flag defaults to archive).
    parser.set_defaults(source=os.environ.get("SOURCE", "finney"))
    args = parser.parse_args()
    cli.setup_logging(args.verbose)
    netuid = cli.require_netuid(parser, args.netuid)
    loaded = cli.registry(args.registry)

    wallet = cli.load_wallet(args.wallet, args.hotkey, args.wallet_path)
    hotkey = args.hotkey_ss58 or (cli.hotkey_address(wallet) if wallet is not None else None)
    if hotkey is None:
        parser.error("give --wallet/--hotkey, or --hotkey-ss58 with --dry-run")
    if wallet is None and not args.dry_run:
        parser.error("submitting needs a wallet; add --dry-run to only print the payload")

    if args.strategy == "lag-copy" and args.copy_hotkey is None:
        parser.error("--strategy lag-copy needs --copy-hotkey")

    host_client = cli.connect(args.network)
    host = BittensorHost(host_client)
    timelock = DrandTimelock()
    strategy: Strategy
    if args.strategy == "lag-copy":
        strategy = LagCopy(
            args.copy_hotkey,
            registry=loaded.registry,
            families=build_families(loaded.registry, frozenset({netuid})),
            host=host,
            netuid=netuid,
            timelock=timelock,
        )
    elif args.strategy == "lazy":
        strategy = PointGuess()
    else:
        strategy = build_strategy(args.strategy)
    families = build_families(loaded.registry, frozenset({netuid}))
    source, snapshotter = source_view(parser, args, host=host, host_client=host_client, loaded=loaded, families=families)
    miner = Miner(
        MinerConfig(
            netuid=netuid,
            hotkey=hotkey,
            loaded=loaded,
            dry_run=args.dry_run,
            lead_blocks=args.lead_blocks,
            fill_gaps=args.strategy not in ("lag-copy", "lazy"),
        ),
        host=host,
        source=source,
        timelock=timelock,
        strategy=strategy,
        wallet=wallet,
        families=families,
        snapshotter=snapshotter,
    )
    log.info("miner %s on netuid %d, strategy %s, %s", hotkey, netuid, args.strategy, "dry run" if args.dry_run else "live")
    if args.dry_run:
        # A round that opened before this miner could see it cannot be built from a lite
        # node; wait for the next open, at most two rounds.
        give_up = time.monotonic() + 2 * loaded.registry.delta_blocks * loaded.registry.block_seconds
        while miner.step(force=True) is None:
            if time.monotonic() > give_up:
                return 1
            log.info("dry run: waiting for the next round's open")
            time.sleep(args.poll_seconds)
        return 0
    # The miner beats after every slot it forecasts and every stage it prepares.
    watchdog = cli.Watchdog(args.stall_minutes * 60)
    miner.progress = watchdog.beat
    watchdog.start()
    while True:
        watchdog.beat()
        try:
            miner.step()
        except Exception as error:
            if not connection_lost(error):
                raise
            log.warning("chain unreachable, retrying: %s: %s", type(error).__name__, error)
        time.sleep(args.poll_seconds)


def source_view(
    parser: argparse.ArgumentParser,
    args: argparse.Namespace,
    *,
    host: HostChain,
    host_client: Any,
    loaded: LoadedRegistry,
    families: list[TargetFamily],
) -> tuple[SourceView, Snapshotter | None]:
    """Snapshots over a lite node, the archive (with `--source archive`) only for blocks
    still missing; the replayed panels as they are."""
    if args.source == cli.REPLAY:
        return cli.source_view(parser, args, host=host, host_client=host_client, loaded=loaded), None
    archive: SourceView | None = None
    lite_name = args.source
    if args.source == "archive":
        archive = ChainSource(cli.connect("archive"), cache_path=args.source_cache, retries=0)
        lite_name = "finney"
    lite = ChainSource(host_client if lite_name == args.network else cli.connect(lite_name))
    path = args.snapshots or args.source_cache
    snapshots = SnapshotSet(sqlite3.connect(str(path)))
    if args.seed_snapshots is not None:
        copied = SnapshotSet.load(str(args.seed_snapshots)).copy_into(snapshots)
        log.info("seeded %d snapshot reads from %s", copied, args.seed_snapshots)
    held = snapshots.span_blocks()
    log.info(
        "source %s with snapshots in %s (%.1f h of history)%s",
        lite_name, path, held * loaded.registry.block_seconds / 3_600,
        "; archive for blocks still missing" if archive is not None else "",
    )
    source = SnapshotSource(
        lite,
        snapshots,
        window=args.state_window,
        tolerance=args.snapshot_tolerance,
        reach=args.state_reach,
        archive=archive,
        head_ttl_s=HEAD_TTL_S,
    )
    return source, miner_snapshotter(source, families)


if __name__ == "__main__":
    raise SystemExit(main())
