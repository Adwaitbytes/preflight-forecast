"""The public forecast board: what a validator's store says, as one JSON document.

    consensus     the latest revealed round: per prune instance, the median of the
                  miners' valid forecasts, how many there were, the free baseline B1 and,
                  once known, the outcome
    leaderboard   the latest settled round's score table (skill, SE, coverage, weight)
    rounds        every settled round's score-table SHA-256, as stored and committed
    reliability   resolved prune forecasts in ten probability bins: mean forecast against
                  observed frequency, for the miners pooled, their consensus and B1

Read only, from the store alone, so the board shows exactly what the validator scored.
`scripts/board.py` writes it and the static page for GitHub Pages.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from statistics import median
from typing import Any

from .codec import Prob, SlotKind
from .engine import InstanceRecord
from .store import Store

BINS = 10


@dataclass
class _Bin:
    forecasts: list[float] = field(default_factory=list[float])
    outcomes: list[bool] = field(default_factory=list[bool])


def _probs(payloads: Mapping[str, Sequence[Any]], slot: int) -> list[float]:
    out: list[float] = []
    for hotkey in sorted(payloads):
        payload = payloads[hotkey]
        if slot < len(payload) and isinstance(payload[slot], Prob):
            out.append(float(payload[slot].p))
    return out


def reliability(pairs: Sequence[tuple[float, bool]]) -> dict[str, Any]:
    """Ten equal-width bins of (forecast, outcome) pairs, with the Brier score overall."""
    bins = [_Bin() for _ in range(BINS)]
    for p, outcome in pairs:
        index = min(BINS - 1, max(0, math.floor(p * BINS)))
        bins[index].forecasts.append(p)
        bins[index].outcomes.append(outcome)
    rows: list[dict[str, Any]] = []
    for i, b in enumerate(bins):
        if not b.forecasts:
            continue
        rows.append(
            {
                "lo": i / BINS,
                "hi": (i + 1) / BINS,
                "mean_forecast": math.fsum(b.forecasts) / len(b.forecasts),
                "observed": sum(b.outcomes) / len(b.outcomes),
                "count": len(b.forecasts),
            }
        )
    brier = math.fsum((p - float(o)) ** 2 for p, o in pairs) / len(pairs) if pairs else None
    return {"bins": rows, "n": len(pairs), "brier": brier}


def _payloads_by_round(store: Store) -> dict[int, dict[str, Sequence[Any]]]:
    out: dict[int, dict[str, Sequence[Any]]] = {}
    for (round_id, hotkey), slots in store.forecasts().items():
        if slots is not None:
            out.setdefault(round_id, {})[hotkey] = slots
    return out


def build_board(
    store: Store,
    *,
    source: str,
    generated_at: str,
    labels: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    names = dict(labels or {})
    payloads = _payloads_by_round(store)
    records = store.records()
    by_round: dict[int, list[InstanceRecord]] = {}
    for rec in records:
        by_round.setdefault(rec.round_id, []).append(rec)

    consensus: dict[str, Any] = {"round": None, "rows": []}
    latest = store.latest_opened_round()
    if latest is not None:
        filed = {rec.slot: rec for rec in by_round.get(latest, [])}
        rows: list[dict[str, Any]] = []
        for slot, family_id, instance in store.instances_of(latest):
            rec = filed.get(slot)
            if rec is None or rec.kind is not SlotKind.PROB:
                continue
            probs = _probs(payloads.get(latest, {}), slot)
            rows.append(
                {
                    "family": family_id,
                    "netuid": instance.netuid,
                    "uid": instance.uid,
                    "hotkey": instance.hotkey,
                    "bucket": instance.bucket,
                    "median": median(probs) if probs else None,
                    "forecasts": len(probs),
                    "baseline": rec.b1.p if isinstance(rec.b1, Prob) else None,
                    "outcome": None if rec.void or not isinstance(rec.truth, bool) else rec.truth,
                    "void": rec.void,
                }
            )
        rows.sort(key=lambda r: (-(r["median"] if r["median"] is not None else -1.0), r["family"], r["netuid"], r["uid"] or 0))
        consensus = {"round": latest, "rows": rows}

    miners: list[dict[str, Any]] = []
    rounds = store.round_scores()
    leaderboard: dict[str, Any] = {"round": None, "sha256": None, "rows": miners}
    committed = {hotkey for group in payloads.values() for hotkey in group}
    if rounds:
        last_round, last_hash, _ = rounds[-1]
        table = store.round_score_table(last_round) or {}
        for m in table.get("miners", []):
            if m["hotkey"] not in committed:
                continue
            miners.append(
                {
                    "uid": m["uid"],
                    "hotkey": m["hotkey"],
                    "name": names.get(m["hotkey"]) or names.get(f"uid{m['uid']}"),
                    "skill": m["skill"],
                    "se": None if m["se"] == float("inf") else m["se"],
                    "coverage": m["coverage"],
                    "rounds": m["rounds"],
                    "family_skill": m["family_skill"],
                    "eligible": m["eligible"],
                    "weight": m["weight"],
                    "status": "eligible" if m["eligible"] else m["reason"],
                }
            )
        miners.sort(key=lambda m: (-m["weight"], -m["skill"], m["uid"]))
        leaderboard = {
            "round": last_round,
            "sha256": last_hash,
            "baselines": table.get("baselines", {}),
            "burned": table.get("burned", False),
            "rows": miners,
        }

    pooled: list[tuple[float, bool]] = []
    medians: list[tuple[float, bool]] = []
    baseline: list[tuple[float, bool]] = []
    for rec in records:
        if rec.kind is not SlotKind.PROB or rec.void or not isinstance(rec.truth, bool):
            continue
        probs = _probs(payloads.get(rec.round_id, {}), rec.slot)
        pooled.extend((p, rec.truth) for p in probs)
        if probs:
            medians.append((median(probs), rec.truth))
        if isinstance(rec.b1, Prob):
            baseline.append((rec.b1.p, rec.truth))

    return {
        "generated_at": generated_at,
        "source": source,
        "registry_sha256": store.meta("registry_sha256"),
        "netuid": store.meta("netuid"),
        "consensus": consensus,
        "leaderboard": leaderboard,
        "rounds": [{"round": r, "sha256": h, "published": p} for r, h, p in rounds],
        "reliability": {
            "miners": reliability(pooled),
            "consensus": reliability(medians),
            "baseline": reliability(baseline),
        },
    }
