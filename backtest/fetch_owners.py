"""Fetch `SubtensorModule.SubnetOwnerHotkey` once a day over the backtest window.

The owner hotkey's UID is where subnets that burn or recycle miner emission send it, so it
is excluded when measuring what an ordinary miner seat earns. Owners change rarely, so a
daily read forward-filled between reads is enough. Shares one connection with
fetch.py's 429 handling. Read-only.

    cd ../preflight && uv run python ../preflight-forecast/backtest/fetch_owners.py
"""

from __future__ import annotations

import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import pandas as pd
from fetch import _client, _is_connection_error, _is_rate_limited, _reconnect  # pyright: ignore[reportPrivateUsage]

DATA = Path(__file__).resolve().parent / "data"
OUT = DATA / "owners.parquet"
DAY = 7200


def fetch_owners(block: int) -> list[tuple[int, int, str]]:
    last: Exception | None = None
    for attempt in range(4):
        try:
            rows = _client().query_map(("SubtensorModule", "SubnetOwnerHotkey"), [], block=block)
            return [(block, int(netuid), str(hotkey)) for netuid, hotkey in rows]
        except Exception as error:  # retried, then raised so a gap is never silent
            last = error
            if _is_rate_limited(error) or _is_connection_error(error):
                _reconnect(_is_rate_limited(error))
            else:
                time.sleep(2.0 * (attempt + 1))
    raise RuntimeError(f"owners at {block}: {last!r}")


def main() -> int:
    blocks = sorted(int(p.stem.split("_")[1]) for p in (DATA / "raw").glob("subnets_*.parquet"))
    daily = sorted({b for b in blocks if (blocks[-1] - b) % DAY == 0} | {blocks[0]})
    rows: list[tuple[int, int, str]] = []
    with ThreadPoolExecutor(max_workers=3) as pool:
        for future in as_completed([pool.submit(fetch_owners, b) for b in daily]):
            rows += future.result()
    frame = pd.DataFrame(rows, columns=["block", "netuid", "owner_hotkey"]).sort_values(["block", "netuid"])
    frame.to_parquet(OUT, index=False)
    print(f"{len(daily)} blocks, {len(frame)} rows -> {OUT}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
