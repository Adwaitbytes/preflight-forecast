"""Fetch historical subnet and neuron state from a Bittensor archive node.

One `SubnetInfoRuntimeApi.get_all_metagraphs` call returns every subnet's metagraph at a
block (burn, pool reserves, moving price, and per-UID hotkey, incentive, emission,
BlockAtRegistration, stake). Each sampled block is cached as two parquet files under
`data/raw/`, so reruns only fetch what is missing. Each process keeps one
long-lived websocket and reads sequentially (concurrent calls on the SDK's sync client
broke its event loop); run at most two shards. The archive rate-limits
connection attempts, so a 429 pauses 65 s before one reconnect, and failed blocks are
retried as a separate pass. Read-only: nothing is signed or sent.

Run from the preflight checkout so its uv environment and chain client are used:

    cd ../preflight && uv run python ../preflight-forecast/backtest/fetch.py --days 60 --every-hours 6
"""

from __future__ import annotations

import argparse
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any

import pandas as pd

ARCHIVE = "wss://archive.chain.opentensor.ai:443"
BLOCKS_PER_HOUR = 300
RAW = Path(__file__).resolve().parent / "data" / "raw"
U64_FIXED = 2**32  # moving_price is an I96F32 fixed point

SUBNET_FIELDS = (
    "burn",
    "alpha_in",
    "alpha_out",
    "tao_in",
    "alpha_out_emission",
    "alpha_in_emission",
    "tao_in_emission",
    "subnet_emission",
    "subnet_volume",
    "tempo",
    "immunity_period",
    "num_uids",
    "max_uids",
    "registration_allowed",
    "network_registered_at",
    "min_burn",
    "max_burn",
)


def _client() -> Any:
    from preflight.core.chain.network import Network, client_for

    return client_for(Network.resolve(ARCHIVE))


def _paths(block: int) -> tuple[Path, Path]:
    return RAW / f"subnets_{block}.parquet", RAW / f"neurons_{block}.parquet"


def _int(value: Any) -> int:
    return int(value) if value is not None else 0


def _frames(block: int, graphs: list[Any]) -> tuple[pd.DataFrame, pd.DataFrame]:
    subnets: list[dict[str, Any]] = []
    neurons: dict[str, list[Any]] = {
        k: []
        for k in (
            "netuid",
            "uid",
            "hotkey",
            "coldkey",
            "incentive",
            "emission",
            "dividends",
            "block_at_registration",
            "validator_permit",
            "total_stake",
            "last_update",
        )
    }
    for graph in graphs:
        if not graph:
            continue
        netuid = int(graph["netuid"])
        row: dict[str, Any] = {"block": block, "netuid": netuid}
        for field in SUBNET_FIELDS:
            value = graph.get(field)
            row[field] = int(value) if isinstance(value, (int, bool)) else _int(value)
        price = graph.get("moving_price")
        row["moving_price"] = (int(price["bits"]) / U64_FIXED) if isinstance(price, dict) else None
        subnets.append(row)
        hotkeys = list(graph.get("hotkeys") or [])
        n = len(hotkeys)

        def column(name: str, n: int = n, graph: Any = graph) -> list[Any]:
            values = list(graph.get(name) or [])
            return values + [None] * (n - len(values)) if len(values) < n else values[:n]

        neurons["netuid"] += [netuid] * n
        neurons["uid"] += list(range(n))
        neurons["hotkey"] += [str(h) for h in hotkeys]
        neurons["coldkey"] += [str(c) for c in column("coldkeys")]
        neurons["incentive"] += column("incentives")
        neurons["emission"] += column("emission")
        neurons["dividends"] += column("dividends")
        neurons["block_at_registration"] += column("block_at_registration")
        neurons["validator_permit"] += column("validator_permit")
        neurons["total_stake"] += column("total_stake")
        neurons["last_update"] += column("last_update")
    neuron_frame = pd.DataFrame(neurons)
    neuron_frame.insert(0, "block", block)
    for name in ("incentive", "emission", "dividends", "block_at_registration", "total_stake", "last_update"):
        neuron_frame[name] = pd.to_numeric(neuron_frame[name], errors="coerce").astype("float64")
    neuron_frame["validator_permit"] = neuron_frame["validator_permit"].astype("boolean")
    return pd.DataFrame(subnets), neuron_frame


RATE_LIMIT_PAUSE = 65.0  # the endpoint's connection-attempt window is 60 s


def _is_rate_limited(error: Exception) -> bool:
    text = repr(error)
    return "429" in text or "rate limited" in text or "rate_exceeded" in text


def _is_connection_error(error: Exception) -> bool:
    import bittensor as bt

    return isinstance(error, (bt.ConnectionNotReady, bt.RpcConnectionError, ConnectionError, TimeoutError))


_reconnect_lock = threading.Lock()


def _reconnect(rate_limited: bool) -> None:
    """Replace the shared client once, however many threads saw it fail. A 429 means too
    many connection attempts, so wait out the policy window before opening another."""
    from preflight.core.chain.network import Network, drop_client

    with _reconnect_lock:
        if rate_limited:
            print(f"rate limited, pausing {RATE_LIMIT_PAUSE:.0f}s before reconnecting", flush=True)
            time.sleep(RATE_LIMIT_PAUSE)
        drop_client(Network.resolve(ARCHIVE))


def fetch_block(block: int) -> tuple[int, str]:
    """Fetch one block over the shared client. Failures are returned, not retried here:
    the caller retries failed blocks in a later pass instead of hammering the endpoint."""
    subnet_path, neuron_path = _paths(block)
    if subnet_path.exists() and neuron_path.exists():
        return block, "cached"
    try:
        with _reconnect_lock:  # wait while another thread is reconnecting
            pass
        graphs = _client().runtime(("SubnetInfoRuntimeApi", "get_all_metagraphs"), [], block=block)
        subnets, neurons = _frames(block, list(graphs or []))
        if subnets.empty:
            raise RuntimeError("empty metagraph list")
        neurons.to_parquet(neuron_path.with_suffix(".tmp"), index=False)
        subnets.to_parquet(subnet_path.with_suffix(".tmp"), index=False)
        neuron_path.with_suffix(".tmp").rename(neuron_path)
        subnet_path.with_suffix(".tmp").rename(subnet_path)
        return block, "fetched"
    except Exception as error:  # reported per block and retried in the next pass
        if _is_rate_limited(error) or _is_connection_error(error):
            _reconnect(_is_rate_limited(error))
        return block, f"failed: {error!r}"[:300]


class BudgetExhausted(RuntimeError):
    """The archive refused historical work for the rest of its budget window: stop, keep
    what is cached, and resume another day rather than keep knocking."""


def run_pass(blocks: list[int], threads: int, started: float) -> list[int]:
    failed: list[int] = []
    with ThreadPoolExecutor(max_workers=threads) as pool:
        futures = [pool.submit(fetch_block, b) for b in blocks]
        for done, future in enumerate(as_completed(futures), 1):
            block, status = future.result()
            if status.startswith("failed"):
                failed.append(block)
            if status != "cached" or done % 50 == 0:
                print(f"[{done}/{len(blocks)} {time.time() - started:6.0f}s] {block} {status}", flush=True)
            if "budget_exhausted" in status:
                for pending in futures:
                    pending.cancel()
                raise BudgetExhausted(status)
    return failed


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--days", type=float, default=60.0)
    parser.add_argument("--every-hours", type=float, default=6.0)
    parser.add_argument("--threads", type=int, default=1,
                        help="Concurrent reads on the one connection; the SDK's sync client is only safe at 1")
    parser.add_argument("--shards", type=int, default=1, help="Run this many processes, one connection each")
    parser.add_argument("--shard", type=int, default=0)
    parser.add_argument("--passes", type=int, default=4)
    parser.add_argument("--head", type=int, default=None, help="Anchor block; defaults to a rounded head")
    args = parser.parse_args()
    RAW.mkdir(parents=True, exist_ok=True)
    step = int(args.every_hours * BLOCKS_PER_HOUR)
    head = args.head if args.head is not None else (int(_client().block) // step) * step
    count = int(args.days * 24 / args.every_hours) + 1
    pending = [head - i * step for i in range(count)][args.shard :: args.shards]
    print(f"anchor {head}, {len(pending)} blocks every {step}, from {pending[-1]}", flush=True)
    started = time.time()
    for attempt in range(1, args.passes + 1):
        try:
            pending = run_pass(pending, args.threads, started)
        except BudgetExhausted:
            print("archive historical budget exhausted; stopping with what is cached", flush=True)
            return 2
        print(f"pass {attempt}: {len(pending)} failed", flush=True)
        if not pending:
            return 0
        time.sleep(RATE_LIMIT_PAUSE)
    print(f"gave up on {len(pending)} blocks: {sorted(pending)}", flush=True)
    return 1


if __name__ == "__main__":
    sys.exit(main())
