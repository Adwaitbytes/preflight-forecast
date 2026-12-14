"""Preflight Forecast miner. Forecasts, seals and commits once per round; no axon.

    uv run python neurons/miner.py --netuid 123 --wallet pf-miner --hotkey gbm --strategy trend
    uv run python neurons/miner.py --netuid 123 --hotkey-ss58 5F... --dry-run

A dry run builds and seals the current round's payload, prints it, and exits without
submitting anything. It needs no wallet, only the hotkey address the payload binds to.
"""

from __future__ import annotations

import logging
import time

from forecast import cli
from forecast.drand import DrandTimelock
from forecast.host import BittensorHost
from forecast.miner import Miner, MinerConfig
from forecast.source import ChainSource
from forecast.strategies import STRATEGIES, build_strategy

log = logging.getLogger("forecast.miner")


def main() -> int:
    parser = cli.base_parser(__doc__ or "")
    parser.add_argument("--strategy", choices=sorted(STRATEGIES), default="trend")
    parser.add_argument("--hotkey-ss58", default=None, help="hotkey address, for a dry run without a wallet")
    parser.add_argument("--lead-blocks", type=int, default=25, help="commit this close to the cutoff")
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

    host_client = cli.connect(args.network)
    source_client = host_client if args.source == args.network else cli.connect(args.source)
    miner = Miner(
        MinerConfig(netuid=netuid, hotkey=hotkey, loaded=loaded, dry_run=args.dry_run, lead_blocks=args.lead_blocks),
        host=BittensorHost(host_client),
        source=ChainSource(source_client, cache_path=args.source_cache),
        timelock=DrandTimelock(),
        strategy=build_strategy(args.strategy),
        wallet=wallet,
    )
    log.info("miner %s on netuid %d, strategy %s, %s", hotkey, netuid, args.strategy, "dry run" if args.dry_run else "live")
    if args.dry_run:
        built = miner.step(force=True)
        return 0 if built is not None else 1
    while True:
        try:
            miner.step()
        except (ConnectionError, TimeoutError, OSError) as error:
            log.warning("chain unreachable, retrying: %s", error)
        time.sleep(args.poll_seconds)


if __name__ == "__main__":
    raise SystemExit(main())
