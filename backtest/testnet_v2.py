"""Offline validation of a testnet registry's prune family before it goes live.

The live demo registry (`registry/testnet_demo.json`: 12-hour prunes on the subnets with
the most pool TAO) drew 240 instances in its first 12 hours and none was pruned, so the
baseline B1 (about 0.01) could not be beaten and an honest miner's skill was exactly 0.
This replays a candidate registry's exact instance rule, horizon, history and round
length on the 90-day mainnet panel (6-hour grid) with the miners' own code, and scores
four miners with the validator's engine (`forecast.engine.score`) over weekly windows:

    honest       the `trend` strategy (the light logistic of `forecast.prune_model`)
    persistence  sends B1, computed as validators do
    copier       the honest miner's forecast for the same instance two rounds earlier
                 (the freshest a lag-copier can open), abstaining where it has none
    lazy         skips prunes (every slot abstains)

Rounds are the registry's own length; the panel's state changes every 6 hours, so
consecutive rounds inside one snapshot see the same chain state, as a slow chain would.
Each window's skill is the engine's: against whichever of B1 and B2 lost less over the
previous window.

    uv run python backtest/testnet_v2.py registry/testnet_v2.json [more registries...]
"""

from __future__ import annotations

import math
import statistics
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from forecast.codec import Prob, Slot, SlotKind  # noqa: E402
from forecast.engine import InstanceRecord, Miner, score  # noqa: E402
from forecast.registry import load_registry  # noqa: E402
from forecast.sim.fakes import BlockClock  # noqa: E402
from forecast.sim.worlds import PanelSource  # noqa: E402
from forecast.source import BLOCKS_PER_DAY  # noqa: E402
from forecast.strategies import Persistence, Trend  # noqa: E402
from forecast.targets import Prune, build_families, round_layout  # noqa: E402

DATA = Path(__file__).resolve().parent / "data"
LEAD = 150  # the testnet miners commit this many blocks before the cutoff
WEEK = 7 * BLOCKS_PER_DAY
NAMES = ("honest", "persistence", "copier", "lazy")


def replay(path: Path, view: PanelSource) -> None:
    loaded = load_registry(path)
    base = loaded.registry
    lo, hi = view.range()
    families = build_families(base, frozenset())
    prune = [f for f in families if isinstance(f, Prune)]
    if len(families) != 1 or not prune:
        raise SystemExit(f"{path}: this check replays a registry with one prune family")
    family = prune[0]
    horizon = family.horizon_blocks
    delta = base.delta_blocks
    # The first round needs a full history behind its cutoff, and the miner a day more
    # for its incentive-change feature.
    genesis = lo + base.history_blocks + horizon + BLOCKS_PER_DAY
    genesis -= genesis % delta
    last_round = (hi - horizon - genesis) // delta
    registry = base.model_copy(update={"genesis_block": genesis, "window_rounds": WEEK // delta})
    schedule = registry.schedule
    honest, persistence = Trend(), Persistence()
    miners = [Miner(hotkey=name, uid=i, coldkey=f"ck-{name}") for i, name in enumerate(NAMES)]
    records: list[InstanceRecord] = []
    forecasts: dict[tuple[int, str], tuple[Slot, ...] | None] = {}
    honest_by_key: dict[tuple[int, str], Slot] = {}
    started = time.monotonic()
    for r in range(1, last_round + 1):
        open_block, cutoff = schedule.open(r), schedule.cutoff(r)
        layout = round_layout([family], view, open_block)
        slots: dict[str, list[Slot]] = {name: [] for name in NAMES}
        for item in layout:
            instance = item.instance
            now = cutoff - LEAD
            mine = honest.forecast(family, view, instance, now)
            honest_by_key[(r, instance.key)] = mine
            slots["honest"].append(mine)
            slots["persistence"].append(persistence.forecast(family, view, instance, now))
            slots["copier"].append(honest_by_key.get((r - 2, instance.key)))
            slots["lazy"].append(None)
            truth = family.resolve(view, instance, cutoff, cutoff + horizon)
            records.append(
                InstanceRecord(
                    round_id=r,
                    slot=item.slot,
                    family_id=family.id,
                    key=instance.key,
                    kind=SlotKind.PROB,
                    transform=family.spec.transform,
                    resolution_round=schedule.resolution_round(r, family.spec.horizon_s),
                    persistence=None,
                    b1=family.reference(view, instance, cutoff),
                    truth=truth,
                    void=truth is None,
                )
            )
        for name in NAMES:
            forecasts[(r, name)] = tuple(slots[name])
        if r % 200 == 0:
            print(f"  round {r}/{last_round} ({time.monotonic() - started:.0f} s)", file=sys.stderr, flush=True)

    participants = {r: frozenset(NAMES) for r in range(1, last_round + 1)}
    w = registry.window_rounds
    first_resolution = schedule.resolution_round(1, family.spec.horizon_s)
    last_resolution = schedule.resolution_round(last_round, family.spec.horizon_s)
    ends = list(range(last_resolution, first_resolution + 2 * w - 1, -w))[::-1]
    print(f"\n## {path.name}  ({base.name})")
    print(f"sha256 {loaded.hex}; rounds 1..{last_round} of {delta} blocks, genesis {genesis:,}, "
          f"{len(ends)} weekly windows (the first week only seeds the B1/B2 choice)")
    print("| window | instances | scored | pruned | event rate | B1 mean | baseline | "
          + " | ".join(NAMES) + " |")
    print("|---|---|---|---|---|---|---|" + "---|" * len(NAMES))
    skills: dict[str, list[float]] = {name: [] for name in NAMES}
    totals = [0, 0, 0]
    for i, end in enumerate(ends, 1):
        table = score(registry, records, forecasts, participants, miners, window_end=end, owner_uid=None)
        window = [rec for rec in records if end - w < rec.resolution_round <= end]
        scored = [rec for rec in window if rec.scorable]
        pruned = sum(1 for rec in scored if rec.truth is True)
        b1 = [rec.b1.p for rec in scored if isinstance(rec.b1, Prob)]
        row = {m.hotkey: m.family_skill.get(family.id, math.nan) for m in table.miners}
        for name in NAMES:
            skills[name].append(row[name])
        totals[0] += len(window)
        totals[1] += len(scored)
        totals[2] += pruned
        print(f"| W{i} | {len(window)} | {len(scored)} | {pruned} | {pruned / max(1, len(scored)):.3f} | "
              f"{statistics.fmean(b1) if b1 else math.nan:.3f} | {table.baselines[family.id]} | "
              + " | ".join(f"{row[name]:+.3f}" for name in NAMES) + " |")
    print(f"| all | {totals[0]} | {totals[1]} | {totals[2]} | {totals[2] / max(1, totals[1]):.3f} | | | "
          + " | ".join(_summary(skills[name]) for name in NAMES) + " |")
    print(f"({time.monotonic() - started:.0f} s)", flush=True)


def _summary(values: list[float]) -> str:
    finite = [v for v in values if math.isfinite(v)]
    if not finite:
        return "n/a"
    mean = statistics.fmean(finite)
    sd = statistics.stdev(finite) if len(finite) > 1 else 0.0
    return f"{mean:+.3f} ± {sd:.3f} (min {min(finite):+.3f})"


def main() -> None:
    if len(sys.argv) < 2:
        raise SystemExit(__doc__)
    view = PanelSource(DATA, clock=BlockClock(genesis_time=0.0), candidates=256)
    for arg in sys.argv[1:]:
        replay(Path(arg), view)


if __name__ == "__main__":
    main()
