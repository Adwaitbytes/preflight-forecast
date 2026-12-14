"""Export one real mainnet week of seat turnover for the film's opening field.

Reads the backtest's cached snapshots (read only) and writes, for every UID seat
alive at the first block, the 3-hour step at which its hotkey or registration
block first changed within 7 days (50,400 blocks), or -1 if it never did.
"""

import json
import sys
from pathlib import Path

import pyarrow.parquet as pq

RAW = Path(__file__).resolve().parents[2] / "backtest" / "data" / "raw"
START = 9_621_900
STEP = 900
STEPS = 56  # 56 x 900 = 50,400 blocks, about 7 days


def load(block: int) -> dict[tuple[int, int], tuple[str, float]]:
    path = RAW / f"neurons_{block}.parquet"
    if not path.exists():
        sys.exit(f"missing snapshot {path.name}")
    rows = pq.read_table(path, columns=["netuid", "uid", "hotkey", "block_at_registration"]).to_pylist()
    return {(r["netuid"], r["uid"]): (r["hotkey"], r["block_at_registration"]) for r in rows}


def main(out: Path) -> None:
    base = load(START)
    keys = sorted(base)
    first: dict[tuple[int, int], int] = {}
    for step in range(1, STEPS + 1):
        snap = load(START + step * STEP)
        for k in keys:
            if k not in first and k in snap and snap[k] != base[k]:
                first[k] = step
    netuids = sorted({k[0] for k in keys})
    data = {
        "start_block": START,
        "end_block": START + STEPS * STEP,
        "steps": STEPS,
        "seats": len(keys),
        "replaced": len(first),
        "subnets": len(netuids),
        "netuid": [k[0] for k in keys],
        "step": [first.get(k, -1) for k in keys],
    }
    out.write_text(json.dumps(data, separators=(",", ":")))
    print(f"{data['seats']} seats on {data['subnets']} subnets, {data['replaced']} replaced in 7 days")


if __name__ == "__main__":
    main(Path(sys.argv[1]))
