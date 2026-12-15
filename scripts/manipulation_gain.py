"""The marginal gain of forcing ONE prune outcome, measured with the scoring engine.

    uv run python scripts/manipulation_gain.py

A window of W rounds of N prune instances (the production registry: W = 7, N = 80, BETA
15). Each instance has a true probability q_i drawn around the 7-day base rate (15.3%),
the outcome is drawn from it, and the baseline forecasts the base rate. Miner j forecasts
q_i shrunk towards the base rate by its quality: better quality, more skill. The attacker
is one of them. For one instance with true probability q, the script compares:

    honest   the attacker forecasts its own p, and the outcome happens with probability q
    forced   the attacker forecasts 1.0, and the outcome happens (it registered keys)

and reports the attacker's expected weight change, which `engine.score` computes exactly
from the same records (the real gate, pooling and softmax). Multiplied by E_round and by
the W windows the instance stays in, that is the TAO one forced outcome earns. It also
re-runs every case with a random half of the instances scored (score_share 0.5) to show
what a scoring subset does to the expected gain. Prints markdown; seeded, so repeatable.
"""

from __future__ import annotations

import json
import random
from pathlib import Path
from statistics import fmean

from forecast.codec import Prob, Slot, SlotKind
from forecast.engine import InstanceRecord, Miner, score, scoring_subset
from forecast.registry import Registry, load_registry, parse_registry

ROOT = Path(__file__).resolve().parents[1]
BASE_RATE = 0.153
BASE_BRIER = 0.1313
N = 80
DRAWS = 40
FAMILY = "prune_7d"


def registry() -> Registry:
    """The production registry with prune_7d alone and the gates opened, so the measured
    slope is the softmax's, not a gate's step."""
    data = load_registry(ROOT / "registry" / "v1.json").registry.model_dump(mode="json")
    spec = next(f for f in data["families"] if f["id"] == FAMILY)
    # A one-day horizon so every round counts toward burn-in; the horizon's own effect,
    # one forced prune settling several rounds' instances, is the `repeats` factor.
    spec["horizon_s"] = 86_400
    data.update(families=[spec], n_min=1, s_min=0.0, z=0.0, coverage_min=0.0)
    return parse_registry(json.dumps(data).encode()).registry


def true_probability(rng: random.Random) -> float:
    # Beta(0.6, 3.3): mean 0.153, most UIDs safe, a tail near the prune line.
    return rng.betavariate(0.6, 0.6 * (1 - BASE_RATE) / BASE_RATE)


def table(
    reg: Registry,
    qualities: dict[str, float],
    seed: int,
    target_q: float,
    outcome: bool,
    certain: bool,
    share: float,
) -> float:
    """The attacker's weight for one window, with the target instance (round W, slot 0)
    resolved to `outcome` and, when `certain`, the attacker forecasting 1.0 on it. Every
    other draw depends only on `seed`, so the worlds differ in the target alone."""
    rng = random.Random(seed)
    w = reg.window_rounds
    records: list[InstanceRecord] = []
    forecasts: dict[tuple[int, str], list[Slot]] = {(r, hk): [] for r in range(1, w + 1) for hk in qualities}
    participants = {r: frozenset(qualities) for r in range(1, w + 1)}
    beacon = rng.getrandbits(64).to_bytes(8, "little")
    for r in range(1, w + 1):
        subset = scoring_subset(beacon, r, FAMILY, list(range(N)), share)
        for slot in range(N):
            target = r == w and slot == 0
            q = target_q if target else true_probability(rng)
            happened = rng.random() < q
            records.append(
                InstanceRecord(
                    round_id=r, slot=slot, family_id=FAMILY, key=f"{r}/{slot}", kind=SlotKind.PROB,
                    transform="identity", resolution_round=r, persistence=None, b1=Prob(BASE_RATE),
                    truth=outcome if target else happened, scored=slot in subset,
                )
            )
            for hk, quality in qualities.items():
                # Each model's own error, so no two miners are near-duplicates and pooled.
                noise = rng.gauss(0.0, 0.02)
                p = quality * q + (1 - quality) * BASE_RATE + noise
                if target and certain and hk == "attacker":
                    p = 1.0
                forecasts[(r, hk)].append(Prob(min(max(p, 0.001), 0.999) if p != 1.0 else 1.0))
    miners = [Miner(hk, uid, f"ck-{hk}") for uid, hk in enumerate(sorted(qualities), start=1)]
    result = score(
        reg, records, {k: tuple(v) for k, v in forecasts.items()}, participants, miners,
        window_end=w, owner_uid=None,
    )
    return next(m.weight for m in result.miners if m.hotkey == "attacker")


def expected_gain(reg: Registry, qualities: dict[str, float], q: float, share: float) -> tuple[float, float]:
    """The attacker's mean weight change from forcing the target, and its honest weight."""
    gains: list[float] = []
    weights: list[float] = []
    for seed in range(DRAWS):
        honest = q * table(reg, qualities, seed, q, True, False, share) + (1 - q) * table(
            reg, qualities, seed, q, False, False, share
        )
        forced = table(reg, qualities, seed, q, True, True, share)
        gains.append(forced - honest)
        weights.append(honest)
    return fmean(gains), fmean(weights)


def main() -> int:
    reg = registry()
    w, beta = reg.window_rounds, reg.beta
    n = w * N
    print(f"Registry: prune_7d alone, W = {w} rounds of N = {N} instances, BETA = {beta:g}; {DRAWS} seeded draws per cell.")
    print()
    fields = {
        "tied with the leader": {"attacker": 0.8, "leader": 0.8, "second": 0.5, "third": 0.3},
        "leading": {"attacker": 0.9, "leader": 0.6, "second": 0.5, "third": 0.3},
        "behind the leader": {"attacker": 0.6, "leader": 0.9, "second": 0.5, "third": 0.3},
    }
    print("| Attacker position | q of the forced UID | attacker weight | weight gain per forced outcome | as share of the bound (BETA / 4)(1 - q^2) / (n Lbar_b) | same, with half the instances scored |")
    print("|---|---|---|---|---|---|")
    worst_ratio = 0.0
    for label, qualities in fields.items():
        for q in (0.05, 0.15, 0.5):
            gain, weight = expected_gain(reg, qualities, q, 1.0)
            half, _ = expected_gain(reg, qualities, q, 0.5)
            bound = (beta / 4) * (1 - q * q) / (n * BASE_BRIER)
            ratio = gain / bound
            worst_ratio = max(worst_ratio, ratio)
            print(f"| {label} | {q:.2f} | {weight:.3f} | {gain:+.5f} | {ratio:.2f} | {half:+.5f} |")
    print()
    print(
        f"Largest measured gain over the marginal bound: {worst_ratio:.2f}. One forced outcome is worth"
        f" (weight gain) x E_round in each of the W = {w} rounds it stays in the window."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
