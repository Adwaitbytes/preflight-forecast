"""Turn the raw per-block parquet cache into two analysis panels.

`data/subnet_panel.parquet`: one row per (block, netuid) with the subnet-level targets.
`data/uid_panel.parquet`: one row per (block, netuid, uid) with per-seat state.

Definitions (all read at the sampled block, nothing from the future):
- burn_tao: `Burn(netuid)` in TAO.
- spot_price: TAO per alpha, `SubnetTAO / SubnetAlphaIn`.
- emission_share: the subnet's `tao_in_emission` over the network total at that block.
- miner_pool_alpha: alpha paid to miners in the last epoch, recovered as
  `emission / incentive_share` on pure miner UIDs (no dividends). Falls back to the
  network-wide median ratio of pool to total emission when a subnet has no pure miner.
- owner_share: incentive share held by the subnet owner's hotkey (burn or recycle UID).
- seat_pay_tao_day: miner pool not going to the owner, split evenly over the other
  occupied UIDs, valued at spot price, per day. This is what an average non-owner seat
  earns, the number a prospective miner cares about.
"""

from __future__ import annotations

import argparse
from pathlib import Path

import numpy as np
import pandas as pd

DATA = Path(__file__).resolve().parent / "data"
RAW = DATA / "raw"
RAO = 1e9
U16 = 65535.0
BLOCKS_PER_DAY = 7200


def _load(kind: str, columns: list[str] | None = None) -> pd.DataFrame:
    files = sorted(RAW.glob(f"{kind}_*.parquet"))
    if not files:
        raise FileNotFoundError(f"no {kind} files under {RAW}; run fetch.py first")
    return pd.concat((pd.read_parquet(f, columns=columns) for f in files), ignore_index=True)


def _owners(blocks: np.ndarray) -> pd.DataFrame:
    """Owner hotkey per (block, netuid), carried forward from the latest earlier read, or the
    nearest read when none is earlier. The archive's historical budget ran out before the
    daily owner reads, so `owners.parquet` holds a single read at head: subnets whose
    owner hotkey changed in the window are attributed the current one."""
    owners = pd.read_parquet(DATA / "owners.parquet").sort_values("block")
    grid = pd.DataFrame({"block": np.sort(blocks)})
    out = []
    for netuid, group in owners.groupby("netuid"):
        merged = pd.merge_asof(grid, group[["block", "owner_hotkey"]], on="block", direction="backward")
        nearest = pd.merge_asof(grid, group[["block", "owner_hotkey"]], on="block", direction="nearest")
        merged["owner_hotkey"] = merged["owner_hotkey"].fillna(nearest["owner_hotkey"])
        merged["netuid"] = netuid
        out.append(merged)
    return pd.concat(out, ignore_index=True)


GRID = 1800  # 6 hours; the cache also holds denser blocks, which are left out so every series is evenly spaced


def build(max_days: float | None = None) -> tuple[pd.DataFrame, pd.DataFrame]:
    subnets = _load("subnets")
    head = int(subnets["block"].max())
    on_grid = set(subnets["block"][(head - subnets["block"]) % GRID == 0].tolist())
    floor = head - int(max_days * BLOCKS_PER_DAY) if max_days is not None else -1
    start = head
    while start - GRID in on_grid and start - GRID >= floor:  # lags shift by rows: keep the unbroken run
        start -= GRID
    subnets = subnets[subnets["block"].isin(on_grid) & (subnets["block"] >= start)]
    neurons = _load(
        "neurons",
        ["block", "netuid", "uid", "hotkey", "incentive", "emission", "dividends",
         "block_at_registration", "validator_permit", "total_stake", "last_update"],
    )
    neurons = neurons[neurons["block"].isin(subnets["block"].unique())]
    owners = _owners(subnets["block"].unique())
    neurons = neurons.merge(owners, on=["block", "netuid"], how="left")
    neurons["is_owner"] = neurons["hotkey"] == neurons["owner_hotkey"]
    neurons["inc_share"] = neurons["incentive"].fillna(0.0) / U16

    pure = neurons[(neurons["dividends"].fillna(0) == 0) & (neurons["inc_share"] > 1e-4)]
    pool = (pure["emission"] / pure["inc_share"]).groupby([pure["block"], pure["netuid"]]).median()
    pool = pool.rename("miner_pool_alpha").reset_index()

    neurons["owner_inc"] = neurons["inc_share"].where(neurons["is_owner"], 0.0)
    neurons["paid"] = neurons["inc_share"] > 0
    per_subnet = neurons.groupby(["block", "netuid"]).agg(
        total_emission=("emission", "sum"),
        owner_share=("owner_inc", "sum"),
        occupied=("uid", "size"),
        owner_uids=("is_owner", "sum"),
        top_share=("inc_share", "max"),
        paid_uids=("paid", "sum"),
    ).reset_index()
    per_subnet = per_subnet.merge(pool, on=["block", "netuid"], how="left")
    ratio = (per_subnet["miner_pool_alpha"] / per_subnet["total_emission"]).replace([np.inf, -np.inf], np.nan)
    fallback = float(ratio.median())
    per_subnet["miner_pool_alpha"] = per_subnet["miner_pool_alpha"].fillna(per_subnet["total_emission"] * fallback)

    panel = subnets.merge(per_subnet, on=["block", "netuid"], how="left")
    panel = panel[panel["netuid"] != 0].copy()  # root has no miners, burn or pool
    panel["burn_tao"] = panel["burn"] / RAO
    panel["spot_price"] = np.where(panel["alpha_in"] > 0, panel["tao_in"] / panel["alpha_in"].clip(lower=1), np.nan)
    total_tao_in = panel.groupby("block")["tao_in_emission"].transform("sum")
    panel["emission_share"] = panel["tao_in_emission"] / total_tao_in.replace(0, np.nan)
    epochs_per_day = BLOCKS_PER_DAY / (panel["tempo"] + 1)
    others = (panel["occupied"] - panel["owner_uids"]).clip(lower=1)
    panel["seat_pay_tao_day"] = (
        panel["miner_pool_alpha"] * (1 - panel["owner_share"]) / others * panel["spot_price"] * epochs_per_day / RAO
    )
    panel = panel.sort_values(["netuid", "block"]).reset_index(drop=True)

    uid = neurons[["block", "netuid", "uid", "hotkey", "inc_share", "emission", "dividends",
                   "block_at_registration", "validator_permit", "total_stake", "last_update", "is_owner"]].copy()
    uid = uid[uid["netuid"] != 0]
    uid["hotkey"] = uid["hotkey"].astype("category").cat.codes.astype("int32")
    for name in ("inc_share", "emission", "dividends", "total_stake"):
        uid[name] = uid[name].astype("float32")
    for name in ("block", "block_at_registration", "last_update"):
        uid[name] = uid[name].fillna(-1).astype("int64")
    uid["netuid"] = uid["netuid"].astype("int16")
    uid["uid"] = uid["uid"].astype("int16")
    uid["validator_permit"] = uid["validator_permit"].fillna(False).astype(bool)
    uid = uid.sort_values(["netuid", "uid", "block"]).reset_index(drop=True)
    return panel, uid


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--max-days", type=float, default=None,
                        help="Keep at most this much history before head; 41.25 rebuilds the panel of the "
                             "single-split tables, the default keeps the whole unbroken run")
    panel, uid = build(parser.parse_args().max_days)
    panel.to_parquet(DATA / "subnet_panel.parquet", index=False)
    uid.to_parquet(DATA / "uid_panel.parquet", index=False)
    print(f"subnet panel {panel.shape}, blocks {panel['block'].min()}..{panel['block'].max()}, "
          f"{panel['block'].nunique()} snapshots, {panel['netuid'].nunique()} subnets")
    print(f"uid panel {uid.shape}")


if __name__ == "__main__":
    main()
