"""What a forced prune costs against what it could earn, from the backtest's mainnet panel.

    uv run python scripts/manipulation_cost.py [--registry registry/v1.json]

The threat (MECHANISM.md section 5.9): a miner registers keys on a target subnet to push
a UID out, so its own "will be pruned" forecast comes true. On a full subnet every
registration replaces the lowest non-immune UID, so forcing the UID at prune rank k costs
k + 1 registrations, each paying the burn, which then rises 26% per registration.

Cost side: the burn of every prune-universe subnet (the full subnets with the most pool
TAO, as the family draws them) at every panel block. Gain side: the section 5.9 bound,
Gain <= W * E_round * (BETA / 4) * omega * L_max / (n * Lbar_b), with the registry's
W, BETA, omega and instance counts, L_max = 1 (Brier), and Lbar_b the base-rate Brier
the backtest measured. E_round is the miner emission of one round on the host subnet, in
TAO; the script prints the emission at which one forced prune would break even, and
compares it with what mainnet subnets actually paid their miners over the same blocks.
Prints markdown; every number comes from backtest/data.
"""

from __future__ import annotations

import argparse
from collections import defaultdict
from pathlib import Path
from statistics import median, quantiles
from typing import Any

from forecast.registry import load_registry

ROOT = Path(__file__).resolve().parents[1]
PANEL = ROOT / "backtest" / "data" / "subnet_panel.parquet"
BURN_INCREASE = 1.26
# Base-rate Brier of the prune label, backtest/REPORT.md (results/prune.md): the typical
# baseline loss a forced outcome is measured against.
BASE_BRIER = {86_400: 0.0334, 604_800: 0.1313}
RAO = 1e9
BLOCKS_PER_DAY = 7_200


def quantile_row(values: list[float]) -> tuple[float, float, float, float]:
    deciles = quantiles(values, n=10)
    return min(values), deciles[0], median(values), deciles[-1]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--registry", type=Path, default=ROOT / "registry" / "v1.json")
    args = parser.parse_args()
    import pyarrow.parquet as pq

    registry = load_registry(args.registry).registry
    rows: list[dict[str, Any]] = pq.read_table(PANEL).to_pylist()
    by_block: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        by_block[int(row["block"])].append(row)
    prune_specs = [s for s in registry.enabled if s.family == "prune"]
    universe_size = max(s.subnets for s in prune_specs)

    universe_burns: list[float] = []
    lowest_burns: list[float] = []
    miner_tao_day: dict[int, list[float]] = defaultdict(list)
    for block in sorted(by_block):
        subnets = [r for r in by_block[block] if int(r["netuid"]) != 0]
        full = [r for r in subnets if r["num_uids"] is not None and r["num_uids"] >= r["max_uids"]]
        top = sorted(full, key=lambda r: (-(r["tao_in"] or 0), int(r["netuid"])))[:universe_size]
        burns = [float(r["burn_tao"]) for r in top if r["burn_tao"] is not None]
        universe_burns.extend(burns)
        if burns:
            lowest_burns.append(min(burns))
        for r in subnets:
            pool, price, tempo = r["miner_pool_alpha"], r["moving_price"], r["tempo"]
            if pool is None or price is None or not tempo:
                continue
            miner_tao_day[int(r["netuid"])].append(pool / RAO * price * BLOCKS_PER_DAY / (tempo + 1))

    blocks = sorted(by_block)
    days = (blocks[-1] - blocks[0]) / BLOCKS_PER_DAY
    print(f"Panel: {len(blocks)} blocks, {blocks[0]:,} to {blocks[-1]:,} ({days:.0f} days); registry {registry.name}")
    print()
    print("| Burn on the prune universe (TAO) | min | p10 | median | p90 |")
    print("|---|---|---|---|---|")
    lo, p10, mid, p90 = quantile_row(universe_burns)
    print(f"| every universe subnet, every block | {lo:.4f} | {p10:.4f} | {mid:.4f} | {p90:.4f} |")
    lo, p10, mid, p90 = quantile_row(lowest_burns)
    print(f"| cheapest universe subnet per block | {lo:.4f} | {p10:.4f} | {mid:.4f} | {p90:.4f} |")
    print()

    print("| Forced prune at rank k | registrations | cost at the median burn (TAO) | at the cheapest-subnet median (TAO) |")
    print("|---|---|---|---|")
    cheapest = median(lowest_burns)
    for k in (0, 1, 3, 7):
        factor = sum(BURN_INCREASE**i for i in range(k + 1))
        print(f"| {k} | {k + 1} | {factor * median(universe_burns):.3f} | {factor * cheapest:.3f} |")
    print()

    w, beta, kappa = registry.window_rounds, registry.beta, registry.kappa
    round_days = registry.delta_blocks / BLOCKS_PER_DAY
    slope = w * (beta / 4.0)
    per_unit = 0.0  # Gain per TAO of round emission, summed over the prune families one forced prune hits
    print("| Family | omega | instances per window n | Lbar_b | dS_max = omega / (n Lbar_b) | rounds one prune settles |")
    print("|---|---|---|---|---|---|")
    for spec in prune_specs:
        n = w * spec.subnets * spec.per_subnet
        lbar = BASE_BRIER[spec.horizon_s]
        ds = registry.omega(spec.id) * min(2.0, 1.0 / (n * lbar))
        repeats = max(1, min(w, -(-registry.horizon_blocks(spec) // registry.delta_blocks)))
        per_unit += repeats * slope * ds
        print(f"| {spec.id} | {registry.omega(spec.id):.3f} | {n} | {lbar} | {ds:.5f} | {repeats} |")
    print()
    print(f"Gain per forced prune <= {per_unit:.4f} x E_round (W = {w}, BETA = {beta}, both prune families).")
    print()
    pay = sorted(median(v) for v in miner_tao_day.values() if v)
    lo, p10, mid, p90 = quantile_row(pay)
    print("| Miner emission per subnet, median over the panel (TAO/day) | min | p10 | median | p90 | max |")
    print("|---|---|---|---|---|---|")
    print(f"| {len(pay)} subnets | {lo:.2f} | {p10:.2f} | {mid:.2f} | {p90:.2f} | {pay[-1]:.4g} |")
    print()
    print(f"| Host miner emission (TAO/day) | gain bound per forced prune (TAO) | burn KAPPA = {kappa:g} needs (TAO) | universe burns that clear it |")
    print("|---|---|---|---|")
    for label, per_day in (("p10 subnet", p10), ("median subnet", mid), ("p90 subnet", p90)):
        gain = per_unit * per_day * round_days
        need = kappa * gain
        share = sum(1 for b in universe_burns if b >= need) / len(universe_burns)
        print(f"| {per_day:.2f} ({label}) | {gain:.2f} | {need:.2f} | {share:.1%} |")
    print()
    for burn in (median(universe_burns), max(universe_burns)):
        print(
            f"A burn of {burn:.4f} TAO clears the bound only while the host pays miners at most"
            f" {burn / (kappa * per_unit * round_days):.4f} TAO/day."
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
