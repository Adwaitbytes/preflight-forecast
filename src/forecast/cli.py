"""What the miner and validator entry points share: flags, logging, connections, wallets.

Flags fall back to the environment variables TESTNET.md uses (NETWORK, SOURCE, NETUID,
WALLET, HOTKEY), so the runbook commands work unchanged.

`--source replay` stands the backtest's cached mainnet panels in for a source chain, for
a localnet run (docs/LOCALNET_RUN.md); everything else reads a live chain.
"""

from __future__ import annotations

import argparse
import faulthandler
import logging
import os
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from .chain import resolve_endpoint
from .host import HostChain
from .registry import LoadedRegistry, load_registry
from .source import ChainSource, SourceView

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_REGISTRY = ROOT / "registry" / "testnet.json"
DEFAULT_PANELS = ROOT / "backtest" / "data"
REPLAY = "replay"


def base_parser(description: str) -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=description)
    parser.add_argument("--netuid", type=int, default=_env_int("NETUID"), help="host subnet (env NETUID)")
    parser.add_argument(
        "--network",
        default=os.environ.get("NETWORK", "test"),
        help="host chain: test, finney, local or a ws(s):// URL (env NETWORK)",
    )
    parser.add_argument(
        "--source",
        default=os.environ.get("SOURCE", "archive"),
        help="chain the targets live on; needs history, so an archive (env SOURCE);"
        " 'replay' replays the backtest's mainnet panels onto the host's blocks",
    )
    parser.add_argument(
        "--replay-panels",
        type=Path,
        default=DEFAULT_PANELS,
        help="replay only: directory holding subnet_panel.parquet and uid_panel.parquet",
    )
    parser.add_argument(
        "--replay-origin",
        type=int,
        default=_env_int("REPLAY_ORIGIN"),
        help="replay only: the mainnet block shown at host block 0 (env REPLAY_ORIGIN)",
    )
    parser.add_argument("--registry", type=Path, default=DEFAULT_REGISTRY)
    parser.add_argument(
        "--source-cache",
        type=Path,
        default=Path("source_cache.sqlite"),
        help="disk cache of historical source reads; the public archive meters them",
    )
    parser.add_argument("--wallet", default=os.environ.get("WALLET"), help="wallet name (env WALLET)")
    parser.add_argument("--hotkey", default=os.environ.get("HOTKEY", "default"), help="hotkey name (env HOTKEY)")
    parser.add_argument("--wallet-path", default=None, help="wallets directory (SDK default if unset)")
    parser.add_argument("--dry-run", action="store_true", help="compute and print, never submit")
    parser.add_argument("--poll-seconds", type=float, default=12.0)
    parser.add_argument("-v", "--verbose", action="store_true")
    return parser


def _env_int(name: str) -> int | None:
    value = os.environ.get(name)
    return int(value) if value else None


def setup_logging(verbose: bool) -> None:
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )


def require_netuid(parser: argparse.ArgumentParser, netuid: int | None) -> int:
    if netuid is None:
        parser.error("--netuid (or NETUID) is required")
    return netuid


def registry(path: Path) -> LoadedRegistry:
    loaded = load_registry(path)
    logging.getLogger("forecast").info("registry %s sha256 %s", path.name, loaded.hex)
    return loaded


def connect(network: str) -> Any:
    """A blocking bittensor client. Imported late: loading bittensor takes seconds."""
    import bittensor as bt

    return bt.Subtensor(resolve_endpoint(network))


def source_view(
    parser: argparse.ArgumentParser,
    args: argparse.Namespace,
    *,
    host: HostChain,
    host_client: Any,
    loaded: LoadedRegistry,
) -> SourceView:
    """The source chain the families read: live through the SDK, or the replayed panels."""
    if args.source != REPLAY:
        client = host_client if args.source == args.network else connect(args.source)
        return ChainSource(client, cache_path=args.source_cache)
    if args.replay_origin is None:
        parser.error("--source replay needs --replay-origin (or REPLAY_ORIGIN)")
    from .replay import ReplaySource
    from .sim.fakes import BlockClock
    from .sim.worlds import PanelSource

    block_seconds = loaded.registry.block_seconds
    # The panel's own clock is never read: ReplaySource times every block by the host's.
    panel = PanelSource(args.replay_panels, clock=BlockClock(0.0, block_seconds))
    logging.getLogger("forecast").info(
        "replaying mainnet panels from %s: host block 0 shows mainnet block %d",
        args.replay_panels,
        args.replay_origin,
    )
    return ReplaySource(panel, host, origin=args.replay_origin, block_seconds=block_seconds)


def load_wallet(name: str | None, hotkey: str, path: str | None) -> Any | None:
    """An existing wallet, or None without a name. Never creates keys."""
    if name is None:
        return None
    import bittensor as bt

    return bt.Wallet(name=name, hotkey=hotkey) if path is None else bt.Wallet(name=name, hotkey=hotkey, path=path)


def hotkey_address(wallet: Any) -> str:
    return str(wallet.hotkeypub.ss58_address)


# Exit status of a neuron the watchdog ended: the supervisor relaunches it.
STALLED_EXIT = 75


class Watchdog:
    """Ends the process when the loop stops beating for `limit_s` seconds.

    The SDK's blocking client waits on a request with no timeout, and a request lost with a
    dropped websocket never answers: the loop then hangs, holding up the round's commit or
    the validator's filing. A relaunch reconnects within a minute and, with the snapshot
    set on disk, resumes where it stopped. Every thread's stack goes to stderr first, so
    the hang can be traced from the log."""

    def __init__(
        self,
        limit_s: float,
        *,
        exit: Callable[[int], None] = os._exit,  # pyright: ignore[reportPrivateUsage]
        clock: Callable[[], float] = time.monotonic,
        check_every_s: float = 15.0,
    ) -> None:
        self.limit_s = limit_s
        self._exit = exit
        self._clock = clock
        self._check_every_s = check_every_s
        self._last = clock()
        self._stop = threading.Event()

    def beat(self) -> None:
        self._last = self._clock()

    def stalled(self) -> bool:
        return self._clock() - self._last > self.limit_s

    def check(self) -> bool:
        """End the process if the loop has stalled; whether it had."""
        if not self.stalled():
            return False
        logging.getLogger("forecast").critical(
            "no progress for %.0f s (a request lost with the connection?); exiting for a clean restart",
            self._clock() - self._last,
        )
        faulthandler.dump_traceback(file=sys.stderr, all_threads=True)
        self._exit(STALLED_EXIT)
        return True

    def start(self) -> None:
        threading.Thread(target=self._run, name="watchdog", daemon=True).start()

    def stop(self) -> None:
        self._stop.set()

    def _run(self) -> None:
        while not self._stop.wait(self._check_every_s):
            if self.check():
                return
