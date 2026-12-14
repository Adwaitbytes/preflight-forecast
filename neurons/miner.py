"""Preflight Forecast miner. Forecasts, seals and commits once per round; no axon.

    uv run python neurons/miner.py --netuid 123 --wallet pf-miner --hotkey gbm --strategy trend
    uv run python neurons/miner.py --netuid 123 --hotkey-ss58 5F... --dry-run
    uv run python neurons/miner.py --netuid 123 --wallet pf-copier --strategy lag-copy --copy-hotkey 5F...
    uv run python neurons/miner.py --netuid 123 --wallet pf-lazy --strategy lazy

`lag-copy` and `lazy` are deliberate bad miners for demos and the localnet run: the first
copies another miner's opened forecasts, the second sends today's value as every
quantile and abstains on prune risk.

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
from forecast.sim.actors import PointGuess
from forecast.strategies import STRATEGIES, LagCopy, Strategy, build_strategy
from forecast.targets import build_families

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
    miner = Miner(
        MinerConfig(netuid=netuid, hotkey=hotkey, loaded=loaded, dry_run=args.dry_run, lead_blocks=args.lead_blocks),
        host=host,
        source=cli.source_view(parser, args, host=host, host_client=host_client, loaded=loaded),
        timelock=timelock,
        strategy=strategy,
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
