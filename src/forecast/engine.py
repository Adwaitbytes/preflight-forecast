"""From resolved instances and opened payloads to weights (MECHANISM.md section 4).

One deterministic function of its inputs, with no I/O: the validator calls it on what its
store holds, the simulator on what it replayed, and two honest validators reading the
same chain get the same table and the same u16 weights. Every sum runs in a fixed order
(family, round, slot, uid) through `math.fsum`.

    per instance   L = pinball in g-space (quantile) or Brier (prob); abstain = 2 L_b
    per family     SS = clip(1 - sum L_i / max(sum L_b, eps), -1, 1)
    per miner      S = sum_k omega_k SS_k;  SE = stdev_r(s_r) / sqrt(#rounds)
    gate           n_rounds >= N_MIN, coverage >= 0.8, S > max(S_MIN, Z * SE)
    pooling        same coldkey or near-duplicate payloads: one member per component
    weights        softmax(BETA * S) over the eligible; nobody eligible: all to the owner
"""

from __future__ import annotations

import hashlib
import json
import math
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass, field, replace
from statistics import median

from .codec import Prob, Quantiles, Slot, SlotKind
from .registry import Registry
from .scoring import brier_score, pinball_loss, ratio_skill, softmax_eligible, standard_error
from .targets.base import Truth, inverse, transform

type Forecasts = Mapping[tuple[int, str], tuple[Slot, ...] | None]


@dataclass(frozen=True)
class InstanceRecord:
    """One slot of one round, as the validator filed it at the cutoff and resolved it."""

    round_id: int
    slot: int
    family_id: str
    key: str
    kind: SlotKind
    transform: str
    resolution_round: int
    persistence: float | None  # g(y_C), to move B2 forward; None for prob families
    b1: Slot
    truth: Truth | None = None  # None until resolved
    void: bool = False
    scored: bool = True  # in the drand-drawn scoring subset (registry score_share)

    @property
    def scorable(self) -> bool:
        return self.truth is not None and not self.void and self.scored and self.b1 is not None


@dataclass(frozen=True)
class Miner:
    hotkey: str
    uid: int
    coldkey: str


@dataclass(frozen=True)
class MinerScore:
    uid: int
    hotkey: str
    skill: float
    se: float
    coverage: float
    rounds: int
    instances: int
    family_skill: dict[str, float]
    passes_gate: bool
    eligible: bool
    component: int  # the lowest uid in its pooling component
    weight: float
    reason: str


@dataclass(frozen=True)
class ScoreTable:
    window_end: int
    baselines: dict[str, str]  # family -> "B1" or "B2"
    miners: tuple[MinerScore, ...]
    weights: dict[int, float]
    burned: bool
    owner_uid: int | None
    notes: tuple[str, ...] = field(default=())

    def canonical(self) -> bytes:
        return json.dumps(asdict(self), sort_keys=True, separators=(",", ":"), allow_nan=True).encode()

    @property
    def sha256(self) -> str:
        return hashlib.sha256(self.canonical()).hexdigest()


def scoring_subset(
    randomness: bytes, round_id: int, family_id: str, slots: Sequence[int], share: float
) -> frozenset[int]:
    """The ceil(share * N) slots of one round's family that are scored: those with the
    smallest SHA-256 of the drand randomness, the round, the family and the slot. The
    randomness is the beacon at the resolve block, unknown while the outcome can be moved."""
    if share >= 1.0:
        return frozenset(slots)
    m = max(1, math.ceil(share * len(slots)))
    ranked = sorted(
        slots, key=lambda s: hashlib.sha256(randomness + f"{round_id}:{family_id}:{s}".encode()).digest()
    )
    return frozenset(ranked[:m])


def loss(slot: Slot, truth: Truth, record: InstanceRecord, levels: Sequence[float]) -> float:
    if record.kind is SlotKind.QUANTILE:
        if not isinstance(slot, Quantiles) or isinstance(truth, bool):
            raise ValueError(f"{record.key}: a quantile slot needs quantiles and a number")
        values = [transform(v, record.transform) for v in slot.values]
        return pinball_loss(values, levels, transform(float(truth), record.transform))
    if not isinstance(slot, Prob) or not isinstance(truth, bool):
        raise ValueError(f"{record.key}: a prob slot needs a probability and an outcome")
    return brier_score(slot.p, truth)


def _valid(slot: Slot, kind: SlotKind, k: int) -> bool:
    if kind is SlotKind.QUANTILE:
        return isinstance(slot, Quantiles) and len(slot.values) == k
    return isinstance(slot, Prob)


def lagged_ensemble(
    record: InstanceRecord,
    previous: InstanceRecord | None,
    forecasts: Forecasts,
    hotkeys: Sequence[str],
    k: int,
) -> Slot:
    """B2: the slot-wise median of round r-1's valid forecasts for the same instance,
    moved forward by the persistence change. Exists only with three or more forecasts."""
    if previous is None:
        return None
    slots: list[Slot] = []
    for hotkey in hotkeys:
        payload = forecasts.get((previous.round_id, hotkey))
        if payload is None or previous.slot >= len(payload):
            continue
        slot = payload[previous.slot]
        if _valid(slot, record.kind, k):
            slots.append(slot)
    if len(slots) < 3:
        return None
    if record.kind is SlotKind.PROB:
        return Prob(p=median(s.p for s in slots if isinstance(s, Prob)))
    if record.persistence is None or previous.persistence is None:
        return None
    shift = record.persistence - previous.persistence
    columns = zip(
        *(
            [transform(v, record.transform) for v in s.values]
            for s in slots
            if isinstance(s, Quantiles)
        ),
        strict=True,
    )
    return Quantiles(values=tuple(inverse(median(c) + shift, record.transform) for c in columns))


@dataclass
class _Sums:
    miner: list[float] = field(default_factory=list[float])
    base: list[float] = field(default_factory=list[float])


class _UnionFind:
    def __init__(self, items: Sequence[int]) -> None:
        self.parent = {i: i for i in items}

    def find(self, i: int) -> int:
        while self.parent[i] != i:
            self.parent[i] = self.parent[self.parent[i]]
            i = self.parent[i]
        return i

    def union(self, a: int, b: int) -> None:
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            self.parent[max(ra, rb)] = min(ra, rb)


def _near_identical(a: Slot, b: Slot, kind: SlotKind, how: str, tol: float) -> bool:
    if isinstance(a, Quantiles) and isinstance(b, Quantiles) and kind is SlotKind.QUANTILE:
        return all(
            abs(transform(x, how) - transform(y, how)) <= tol
            for x, y in zip(a.values, b.values, strict=True)
        )
    if isinstance(a, Prob) and isinstance(b, Prob):
        return abs(a.p - b.p) <= tol
    return False


def near_duplicate_pairs(
    registry: Registry,
    miners: Sequence[Miner],
    forecasts: Forecasts,
    layouts: Mapping[int, Sequence[InstanceRecord]],
    rounds: Sequence[int],
) -> list[tuple[int, int]]:
    """Pairs of uids whose payloads are near-identical in at least half of the rounds they
    both forecast (section 4.7). Sealed payloads cannot be copied within a round, so this
    is one operator, or one public model, behind both hotkeys."""
    rule = registry.near_duplicate
    pairs: list[tuple[int, int]] = []
    for i, a in enumerate(miners):
        for b in miners[i + 1 :]:
            shared = near = 0
            for r in rounds:
                pa, pb = forecasts.get((r, a.hotkey)), forecasts.get((r, b.hotkey))
                layout = layouts.get(r)
                if pa is None or pb is None or layout is None:
                    continue
                both = [
                    rec
                    for rec in layout
                    if rec.slot < len(pa) and rec.slot < len(pb)
                    and pa[rec.slot] is not None and pb[rec.slot] is not None
                ]
                if not both:
                    continue
                shared += 1
                close = sum(
                    _near_identical(pa[rec.slot], pb[rec.slot], rec.kind, rec.transform, rule.tolerance)
                    for rec in both
                )
                if close >= rule.slot_share * len(both):
                    near += 1
            if shared and near >= rule.round_share * shared:
                pairs.append((min(a.uid, b.uid), max(a.uid, b.uid)))
    return pairs


def score(
    registry: Registry,
    records: Sequence[InstanceRecord],
    forecasts: Forecasts,
    participants: Mapping[int, frozenset[str]],
    miners: Sequence[Miner],
    *,
    window_end: int,
    owner_uid: int | None,
) -> ScoreTable:
    """The score table and weights for the window of resolution rounds ending at
    `window_end`. `records` holds every instance filed so far, resolved or not;
    `participants[r]` is who held a UID at C_r; `miners` is who holds one now."""
    levels = registry.quantile_levels
    k = registry.k
    w = registry.window_rounds
    families = [spec.id for spec in registry.enabled]
    eps = {spec.id: spec.eps for spec in registry.enabled}
    daily = {spec.id for spec in registry.enabled if spec.is_daily}
    ordered_miners = sorted(miners, key=lambda m: m.uid)
    all_hotkeys = sorted({hk for group in participants.values() for hk in group})

    ordered = sorted(records, key=lambda r: (r.family_id, r.round_id, r.slot))
    by_key = {(r.round_id, r.key): r for r in ordered}
    layouts: dict[int, list[InstanceRecord]] = {}
    for rec in ordered:
        layouts.setdefault(rec.round_id, []).append(rec)

    b2 = {
        (rec.round_id, rec.slot): lagged_ensemble(
            rec, by_key.get((rec.round_id - 1, rec.key)), forecasts, all_hotkeys, k
        )
        for rec in ordered
        if rec.scorable
    }

    # Section 4.2: each family's baseline for this window is whichever of B1 and B2 lost
    # less over the previous window, on the instances where both exist.
    choice: dict[str, str] = {}
    for fam in families:
        b1_losses: list[float] = []
        b2_losses: list[float] = []
        for rec in ordered:
            if rec.family_id != fam or not rec.scorable:
                continue
            if not window_end - w <= rec.resolution_round < window_end:
                continue
            ens = b2[(rec.round_id, rec.slot)]
            if ens is None or rec.truth is None:
                continue
            b1_losses.append(loss(rec.b1, rec.truth, rec, levels))
            b2_losses.append(loss(ens, rec.truth, rec, levels))
        choice[fam] = "B2" if b2_losses and math.fsum(b2_losses) < math.fsum(b1_losses) else "B1"

    in_window = [
        rec
        for rec in ordered
        if rec.scorable and window_end - w < rec.resolution_round <= window_end
    ]

    def baseline_of(rec: InstanceRecord) -> Slot:
        if choice[rec.family_id] == "B2":
            ens = b2[(rec.round_id, rec.slot)]
            if ens is not None:
                return ens
        return rec.b1

    baseline_loss = {
        (rec.round_id, rec.slot): loss(baseline_of(rec), rec.truth, rec, levels)
        for rec in in_window
        if rec.truth is not None
    }

    rows: list[MinerScore] = []
    raw_skill: dict[int, float] = {}
    gate: dict[int, bool] = {}
    for miner in ordered_miners:
        fam_sums: dict[str, _Sums] = {}
        round_sums: dict[int, dict[str, _Sums]] = {}
        valid = total = 0
        for rec in in_window:
            if miner.hotkey not in participants.get(rec.round_id, frozenset()) or rec.truth is None:
                continue
            lb = baseline_loss[(rec.round_id, rec.slot)]
            payload = forecasts.get((rec.round_id, miner.hotkey))
            slot = payload[rec.slot] if payload is not None and rec.slot < len(payload) else None
            total += 1
            if _valid(slot, rec.kind, k):
                valid += 1
                li = loss(slot, rec.truth, rec, levels)
            else:
                li = registry.abstain_multiplier * lb
            for sums in (
                fam_sums.setdefault(rec.family_id, _Sums()),
                round_sums.setdefault(rec.resolution_round, {}).setdefault(rec.family_id, _Sums()),
            ):
                sums.miner.append(li)
                sums.base.append(lb)

        def combined(sums: Mapping[str, _Sums]) -> float:
            present = [f for f in families if f in sums]
            weight = math.fsum(registry.omega(f) for f in present)
            return math.fsum(
                registry.omega(f)
                / weight
                * ratio_skill(math.fsum(sums[f].miner), math.fsum(sums[f].base), eps=eps[f])
                for f in present
            )

        skill = combined(fam_sums) if fam_sums else 0.0
        per_round = [combined(round_sums[r]) for r in sorted(round_sums)]
        se = standard_error(per_round)
        daily_rounds = sum(1 for r in round_sums if any(f in daily for f in round_sums[r]))
        coverage = valid / total if total else 0.0
        reasons: list[str] = []
        if daily_rounds < registry.n_min:
            reasons.append(f"burn-in {daily_rounds}/{registry.n_min} rounds")
        if coverage < registry.coverage_min:
            reasons.append(f"coverage {coverage:.2f}")
        bar = max(registry.s_min, registry.z * se)
        if not skill > bar:
            reasons.append(f"S {skill:+.4f} <= {bar:.4f}")
        passes = not reasons
        raw_skill[miner.uid] = skill
        gate[miner.uid] = passes
        rows.append(
            MinerScore(
                uid=miner.uid,
                hotkey=miner.hotkey,
                skill=skill,
                se=se,
                coverage=coverage,
                rounds=daily_rounds,
                instances=total,
                family_skill={
                    f: ratio_skill(math.fsum(s.miner), math.fsum(s.base), eps=eps[f])
                    for f, s in sorted(fam_sums.items())
                },
                passes_gate=passes,
                eligible=False,
                component=miner.uid,
                weight=0.0,
                reason="; ".join(reasons),
            )
        )

    # Section 4.7: pool same-coldkey and near-duplicate miners; keep one per component.
    uf = _UnionFind([m.uid for m in ordered_miners])
    by_coldkey: dict[str, int] = {}
    for miner in ordered_miners:
        if miner.coldkey in by_coldkey:
            uf.union(by_coldkey[miner.coldkey], miner.uid)
        else:
            by_coldkey[miner.coldkey] = miner.uid
    window_rounds = sorted(r for r in layouts if window_end - w < r <= window_end)
    for a, b in near_duplicate_pairs(registry, ordered_miners, forecasts, layouts, window_rounds):
        uf.union(a, b)
    keep: dict[int, int] = {}
    for miner in ordered_miners:
        if not gate[miner.uid]:
            continue
        root = uf.find(miner.uid)
        best = keep.get(root)
        if best is None or raw_skill[miner.uid] > raw_skill[best]:
            keep[root] = miner.uid
    eligible = {uid: raw_skill[uid] for uid in keep.values()}

    weights = softmax_eligible(eligible, beta=registry.beta)
    burned = not weights
    notes: list[str] = []
    if burned:
        if owner_uid is not None:
            weights = {owner_uid: 1.0}
            notes.append("no miner beats the baseline: all weight to the owner, who burns it")
        else:
            notes.append("no miner beats the baseline and the owner holds no UID: no weights")

    final: list[MinerScore] = []
    for row in rows:
        root = uf.find(row.uid)
        reason = row.reason
        if row.passes_gate and row.uid not in eligible:
            reason = f"pooled with uid {keep[root]}"
        final.append(
            replace(
                row,
                eligible=row.uid in eligible,
                component=root,
                weight=weights.get(row.uid, 0.0),
                reason=reason,
            )
        )
    return ScoreTable(
        window_end=window_end,
        baselines=choice,
        miners=tuple(final),
        weights=dict(sorted(weights.items())),
        burned=burned,
        owner_uid=owner_uid,
        notes=tuple(notes),
    )
