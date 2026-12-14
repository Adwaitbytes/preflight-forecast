"""What the miner and validator entry points share: flags, logging, connections, wallets.

Flags fall back to the environment variables TESTNET.md uses (NETWORK, SOURCE, NETUID,
WALLET, HOTKEY), so the runbook commands work unchanged.
"""

from __future__ import annotations

import argparse
import logging
import os
from pathlib import Path
from typing import Any

from .chain import resolve_endpoint
from .registry import LoadedRegistry, load_registry

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_REGISTRY = ROOT / "registry" / "testnet.json"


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
        help="chain the targets live on; needs history, so an archive (env SOURCE)",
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


def load_wallet(name: str | None, hotkey: str, path: str | None) -> Any | None:
    """An existing wallet, or None without a name. Never creates keys."""
    if name is None:
        return None
    import bittensor as bt

    return bt.Wallet(name=name, hotkey=hotkey) if path is None else bt.Wallet(name=name, hotkey=hotkey, path=path)


def hotkey_address(wallet: Any) -> str:
    return str(wallet.hotkeypub.ss58_address)
