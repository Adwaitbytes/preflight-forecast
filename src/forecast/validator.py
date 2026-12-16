"""The validator loop (MECHANISM.md 6.1), one `step` at a time.

    1. snapshot   every round whose cutoff is finalized: commitments and UIDs at C_r,
                  checks S1 to S6, the instance set at O_r, baselines and resolve blocks
    2. open       each admitted commitment once its drand round is out: decrypt locally,
                  parse, check V1 and V2
    3. resolve    each instance once T + finality is final on the source chain
    4. score      the window, the gate, pooling, softmax, the burn-to-owner rule
    5. weights    once per interval through `SetWeights`, which seals them itself when
                  the subnet runs commit-reveal; a dry run prints them instead
    6. audit      each round's score table once every input to it is settled: its
                  SHA-256 is stored, logged and committed on the host subnet

With a `Snapshotter` (snapshots.py), step 0 records the source state the families will
need while it is still at the head, so the validator runs on a lite node.

Every input is pinned to a block or a drand round, so a validator that restarts, or a
second validator, files the same rounds and sets the same weights.
"""

from __future__ import annotations

import json
import logging
import time
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass, field
from typing import Any

from .admission import Opening, admit, open_commitment
from .codec import SlotKind
from .engine import InstanceRecord, Miner, ScoreTable, score, scoring_subset
from .host import HostChain, Submitted
from .registry import LoadedRegistry
from .sealing import Beacon, Timelock, drand_round_at
from .snapshots import Snapshotter, SourceBehind, StatePruned
from .source import SourceView, block_at_or_before, connection_lost
from .store import NewInstance, Pending, Store
from .targets import TargetFamily, build_families, round_layout

SPEC_VERSION = 1
# An undecryptable payload is retried across this many steps before it counts as a
# failed reveal: a drand relay outage must not zero a miner on one validator only.
MAX_OPEN_ATTEMPTS = 3
# Seconds to wait before each retry of a weight set the connection dropped. Short enough
# that the step finishes well inside one round.
WEIGHTS_RETRY_S: tuple[float, ...] = (15.0, 45.0, 90.0)

log = logging.getLogger("forecast.validator")


@dataclass(frozen=True)
class ValidatorConfig:
    netuid: int
    loaded: LoadedRegistry
    dry_run: bool = False
    weights_interval: int = 360  # blocks; one tempo
    version_key: int = SPEC_VERSION
    commit_score_hash: bool = True
    # How far back a fresh store starts filing rounds, beyond the window and horizons.
    backfill_rounds: int | None = None
    # The validator's hotkey: after a dropped weight set, its LastUpdate says whether the
    # extrinsic landed anyway. Without it a failed set is retried blind.
    hotkey: str | None = None
    weights_retry_s: Sequence[float] = WEIGHTS_RETRY_S


@dataclass
class StepReport:
    head: int
    filed: list[int] = field(default_factory=list[int])
    snapshots: int = 0
    audited: list[int] = field(default_factory=list[int])
    opened: dict[str, int] = field(default_factory=dict[str, int])
    resolved: int = 0
    table: ScoreTable | None = None
    weights_set: bool = False


class Validator:
    def __init__(
        self,
        config: ValidatorConfig,
        *,
        host: HostChain,
        source: SourceView,
        timelock: Timelock,
        store: Store,
        wallet: Any | None = None,
        families: list[TargetFamily] | None = None,
        snapshotter: Snapshotter | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.config = config
        self.sleep = sleep
        self.host = host
        self.source = source
        self.timelock = timelock
        self.store = store
        self.wallet = wallet
        self.registry = config.loaded.registry
        self.schedule = self.registry.schedule
        self.families = families or build_families(self.registry, frozenset({config.netuid}))
        self.by_id = {f.id: f for f in self.families}
        self.snapshotter = snapshotter
        self._opens_recorded: set[int] = set()
        # Head of a weight set that failed without saying whether it landed: the next
        # set first asks the chain, rather than send the same weights twice.
        self._unconfirmed_weights: int | None = None
        store.check_meta("registry_sha256", config.loaded.hex)
        store.check_meta("netuid", str(config.netuid))

    # --- 0. registry ---------------------------------------------------------------------

    def check_registry(self, block: int) -> str | None:
        """Compare our registry hash with the owner's on-chain one. Returns a problem, or
        None when they match. Without a published hash there is nothing to compare."""
        published = self.host.registry_hash(self.config.netuid, block)
        if published is None:
            return "the owner has not published a registry hash on chain"
        if published != self.config.loaded.hex:
            return f"registry mismatch: on chain {published[:16]}..., local {self.config.loaded.hex[:16]}..."
        return None

    # --- 1. snapshot ---------------------------------------------------------------------

    def rounds_to_file(self, finalized: int) -> list[int]:
        closed = self.schedule.last_closed(finalized)
        if closed is None:
            return []
        last = self.store.last_round()
        if last is None:
            longest = max(spec.horizon_s for spec in self.registry.enabled)
            reach = self.schedule.resolution_round(0, longest) + self.registry.window_rounds + 1
            # On a lite node, rounds older than the state window cannot be filed anyway.
            default = 1 if self.snapshotter is not None else reach
            back = self.config.backfill_rounds if self.config.backfill_rounds is not None else default
            first = max(1, closed - back + 1)
        else:
            first = last + 1
        return list(range(first, closed + 1))

    def file_round(self, round_id: int) -> None:
        netuid = self.config.netuid
        cutoff = self.schedule.cutoff(round_id)
        open_block = self.schedule.open(round_id)
        cutoff_time = self.host.timestamp(cutoff)
        try:
            source_open = block_at_or_before(self.source, self.host.timestamp(open_block))
            source_cutoff = block_at_or_before(self.source, cutoff_time)
        except StatePruned as error:
            # The source state of this round is gone from the lite node and was never
            # recorded: the round is filed empty, and so is it on every replay of the set.
            log.warning("round %d filed without instances: %s", round_id, error)
            source_open = source_cutoff = -1

        registered = self.host.uids(netuid, cutoff)
        coldkeys = self.host.coldkeys(sorted(registered), cutoff)
        self.store.save_owner(round_id, self.host.owner_hotkey(netuid, cutoff))
        raw = self.host.commitments(netuid, cutoff)
        admission = admit(
            raw,
            registered=registered,
            open_block=open_block,
            cutoff_block=cutoff,
            cutoff_time=cutoff_time,
            embargo_s=self.schedule.embargo_seconds(),
            earlier_digests=self.store.admitted_digests(),
        )

        filed: list[NewInstance] = []
        layout = round_layout(self.families, self.source, source_open) if source_open >= 0 else []
        for item in layout:
            family = item.family
            # Arithmetic, not a time lookup: every validator files the same block.
            resolve_block = source_cutoff + family.horizon_blocks
            family.record_cutoff(self.source, item.instance, source_cutoff)
            filed.append(
                NewInstance(
                    record=InstanceRecord(
                        round_id=round_id,
                        slot=item.slot,
                        family_id=family.id,
                        key=item.instance.key,
                        kind=family.kind,
                        transform=family.spec.transform,
                        resolution_round=self.schedule.resolution_round(round_id, family.spec.horizon_s),
                        persistence=family.persistence(self.source, item.instance, source_cutoff),
                        b1=family.reference(self.source, item.instance, source_cutoff),
                    ),
                    instance=item.instance,
                    resolve_block=resolve_block,
                )
            )
        self.store.save_round(
            round_id,
            cutoff_block=cutoff,
            cutoff_time=cutoff_time,
            source_open=source_open,
            source_cutoff=source_cutoff,
            participants={hk: (uid, coldkeys.get(hk, "")) for hk, uid in registered.items()},
            admission=admission,
            commitment_blocks={c.hotkey: c.block for c in raw},
            instances=filed,
        )
        rejected = ", ".join(f"{hk[:8]}: {why.value}" for hk, why in sorted(admission.rejected.items()))
        log.info(
            "round %d filed at cutoff %d: %d instances, %d sealed admitted%s",
            round_id,
            cutoff,
            len(filed),
            len(admission.admitted),
            f", rejected {rejected}" if rejected else "",
        )

    def record_next_open(self, finalized: int) -> None:
        """Record the instance set of the round now accepting forecasts. It is drawn at the
        source block of the last host cutoff, which is long out of a lite node's state
        window by the time that round closes and is filed."""
        if finalized < self.schedule.genesis:
            return
        closed = self.schedule.last_closed(finalized) or 0
        if closed in self._opens_recorded:
            return
        try:
            source_open = block_at_or_before(self.source, self.host.timestamp(self.schedule.cutoff(closed)))
        except SourceBehind:
            return
        except StatePruned as error:
            log.warning("round %d opened outside the state window: %s", closed + 1, error)
        else:
            round_layout(self.families, self.source, source_open)
        self._opens_recorded.add(closed)

    # --- 2. open -------------------------------------------------------------------------

    def layout_kinds(self, round_id: int) -> list[SlotKind]:
        return [rec.kind for rec in self.store.records(round_id) if rec.round_id == round_id]

    def open_ready(self) -> dict[str, int]:
        counts: dict[str, int] = {}
        current = self.timelock.current_round()
        kinds_cache: dict[int, list[SlotKind]] = {}
        for round_id, sealed in self.store.sealed_to_open(MAX_OPEN_ATTEMPTS):
            if sealed.reveal_round > current:
                continue
            kinds = kinds_cache.setdefault(round_id, self.layout_kinds(round_id))
            opened = open_commitment(
                sealed,
                round_id=round_id,
                netuid=self.config.netuid,
                registry_hash=self.config.loaded.sha256,
                layout=kinds,
                k=self.registry.k,
                timelock=self.timelock,
            )
            if opened.status is Opening.NOT_READY:
                continue
            final = opened.status is not Opening.UNDECRYPTABLE
            if opened.status is Opening.UNDECRYPTABLE:
                final = self.store.attempts(round_id, sealed.hotkey) + 1 >= MAX_OPEN_ATTEMPTS
            self.store.save_opening(round_id, sealed.hotkey, opened, final=final)
            counts[opened.status.value] = counts.get(opened.status.value, 0) + 1
            if opened.status is not Opening.OK:
                log.info("round %d %s: %s %s", round_id, sealed.hotkey[:8], opened.status.value, opened.detail)
        return counts

    # --- 3. resolve ----------------------------------------------------------------------

    def resolve_ready(self, final_head: int | None = None) -> int:
        """Resolve every instance whose resolve block is final; `final_head` overrides the
        source's, for a replay that has every block it will ever have.

        A round's instances of one family share their resolve block T and resolve
        together. With `score_share` below 1, only a subset of them is scored, drawn from
        the drand randomness of the first round at or after T's time: unknown to anyone
        for the whole horizon, the same for every validator, and fetched again by a replay."""
        if final_head is None:
            final_head = self.source.head() - self.registry.finality_blocks
        groups: dict[tuple[int, str], list[Pending]] = {}
        for pending in self.store.unresolved():
            groups.setdefault((pending.round_id, pending.family_id), []).append(pending)
        done = 0
        for (round_id, family_id), group in sorted(groups.items()):
            first = group[0]
            # Insiders are everyone holding a host UID at a cutoff before T: the round
            # before the resolution round, so wait until it is filed.
            insiders_through = max(round_id, first.resolution_round - 1)
            if any(p.resolve_block > final_head for p in group) or not self.store.has_round(insiders_through):
                continue
            family = self.by_id.get(family_id)
            if family is None:
                for pending in group:
                    self.store.save_resolution(round_id, pending.slot, None, True)
                continue
            scored = self.scored_slots(round_id, family_id, group)
            if scored is None:
                continue  # the beacon round is not out yet
            insiders = self.store.insider_coldkeys(round_id, through=insiders_through)
            for pending in group:
                truth = family.resolve(self.source, pending.instance, pending.source_cutoff, pending.resolve_block)
                void = truth is None or family.void_at_resolve(
                    self.source,
                    pending.instance,
                    pending.source_cutoff,
                    pending.resolve_block,
                    insiders,
                    since=pending.source_open if pending.source_open >= 0 else None,
                )
                self.store.save_resolution(round_id, pending.slot, truth, void, pending.slot in scored)
                done += 1
        return done

    def scored_slots(self, round_id: int, family_id: str, group: list[Pending]) -> frozenset[int] | None:
        slots = [p.slot for p in group]
        share = self.registry.score_share
        if share >= 1.0:
            return frozenset(slots)
        if not isinstance(self.timelock, Beacon):
            raise RuntimeError("score_share below 1 needs a timelock that serves drand randomness")
        try:
            drand_round = drand_round_at(self.source.timestamp(group[0].resolve_block))
        except StatePruned:
            return frozenset()  # T's time was never recorded: nothing of this group is scored
        randomness = self.timelock.randomness(drand_round)
        if randomness is None:
            return None
        return scoring_subset(randomness, round_id, family_id, slots, share)

    # --- 4. score ------------------------------------------------------------------------

    def score(self, head: int) -> ScoreTable:
        window_end = self.schedule.round_for_block(head) or 0
        netuid = self.config.netuid
        registered = self.host.uids(netuid, head)
        coldkeys = self.host.coldkeys(sorted(registered), head)
        owner = self.host.owner_hotkey(netuid, head)
        miners = [Miner(hk, uid, coldkeys.get(hk, hk)) for hk, uid in registered.items()]
        # Two windows back: the baseline choice looks at the previous window, and B2 at r-1.
        since = max(0, window_end - 2 * self.registry.window_rounds - 8)
        return score(
            self.registry,
            self.store.records(since),
            self.store.forecasts(since),
            self.store.participants(since),
            miners,
            window_end=window_end,
            owner_uid=registered.get(owner) if owner is not None else None,
        )

    # --- 5. weights ----------------------------------------------------------------------

    def weights_due(self, head: int) -> bool:
        last = self.store.last_weights_block()
        return last is None or head - last >= self.config.weights_interval

    def submit(self, head: int, table: ScoreTable) -> bool:
        uids = sorted(table.weights)
        values = [table.weights[u] for u in uids]
        if not uids:
            log.warning("no weights to set: no miner is eligible and the owner holds no UID")
            return False
        if self.config.dry_run:
            self.store.log_weights(head, table.sha256, table.weights, submitted=False)
            return False
        if self.wallet is None:
            raise RuntimeError("a wallet is needed to set weights; use --dry-run without one")
        mode = "commit-reveal" if self.host.commit_reveal_enabled(self.config.netuid) else "plain"
        result = self._set_weights(head, uids, values)
        self.store.log_weights(head, table.sha256, table.weights, submitted=result.success)
        if result.success:
            log.info("weights set (%s) for %d uids: %s", mode, len(uids), result.message)
        else:
            log.error("setting weights failed: %s", result.message)
        return result.success

    def _set_weights(self, head: int, uids: list[int], values: list[float]) -> Submitted:
        """Set weights, retrying after a dropped connection. Before each retry the chain is
        asked whether the last attempt landed anyway (LastUpdate at or after `head`), so a
        set is never sent twice: a second one would trip the rate limit at best."""
        if self._unconfirmed_weights is not None and self._weights_landed(self._unconfirmed_weights):
            self._unconfirmed_weights = None
            return Submitted(True, "an earlier set that reported a dropped connection landed on chain")
        result = self._send_weights(head, uids, values)
        self._unconfirmed_weights = None if result.success or not _retryable(result.message) else head
        return result

    def _send_weights(self, head: int, uids: list[int], values: list[float]) -> Submitted:
        netuid = self.config.netuid
        attempts = [0.0, *self.config.weights_retry_s]
        result = Submitted(False, "not attempted")
        for attempt, wait in enumerate(attempts):
            if attempt:
                log.warning(
                    "setting weights failed (%s); retry %d of %d in %.0f s",
                    result.message, attempt, len(attempts) - 1, wait,
                )
                self.sleep(wait)
                if self._weights_landed(head):
                    return Submitted(True, f"landed on chain despite: {result.message}")
            try:
                result = self.host.set_weights(netuid, uids, values, self.config.version_key, self.wallet)
            except Exception as error:
                if not connection_lost(error):
                    raise
                result = Submitted(False, f"{type(error).__name__}: {error}")
            if result.success:
                return result
            if not _retryable(result.message):
                return result
        if self._weights_landed(head):
            return Submitted(True, f"landed on chain despite: {result.message}")
        return result

    def _weights_landed(self, head: int) -> bool:
        if self.config.hotkey is None:
            return False
        try:
            last = self.host.last_update(self.config.netuid, self.config.hotkey)
        except Exception as error:
            if not connection_lost(error):
                raise
            log.warning("could not check whether the weights landed: %s", error)
            return False
        return last is not None and last >= head

    # --- 6. audit ------------------------------------------------------------------------

    def round_table(self, round_id: int) -> ScoreTable:
        """The score table of the window ending at `round_id`, from the store alone: the
        roster and owner at C_r, every record and forecast of round r and earlier. Once
        `Store.round_final` holds, it never changes, so any validator (or
        scripts/recompute_round.py) holding the same snapshot set gets the same hash."""
        since = max(0, round_id - 2 * self.registry.window_rounds - 8)
        roster = self.store.roster(round_id)
        owner = self.store.round_owner(round_id)
        owner_uid = next((m.uid for m in roster if m.hotkey == owner), None)
        return score(
            self.registry,
            [rec for rec in self.store.records(since) if rec.round_id <= round_id],
            {key: slots for key, slots in self.store.forecasts(since).items() if key[0] <= round_id},
            {r: hks for r, hks in self.store.participants(since).items() if r <= round_id},
            roster,
            window_end=round_id,
            owner_uid=owner_uid,
        )

    def audit_ready(self) -> list[int]:
        """Score, store and log every round whose inputs have all settled, in order."""
        last = self.store.last_scored_round()
        first = self.store.first_round()
        if first is None:
            return []
        done: list[int] = []
        round_id = first if last is None else last + 1
        while self.store.round_final(round_id, MAX_OPEN_ATTEMPTS):
            table = self.round_table(round_id)
            self.store.save_round_score(round_id, table.sha256, json.dumps(asdict(table), sort_keys=True))
            log.info("round %d score table sha256 %s", round_id, table.sha256)
            done.append(round_id)
            round_id += 1
        return done

    def publish_latest(self) -> bool:
        """Commit the newest round hash: a Sha256 field and the round number as Raw bytes."""
        scores = self.store.round_scores()
        if not scores or scores[-1][2] or self.config.dry_run or not self.config.commit_score_hash:
            return False
        if self.wallet is None:
            return False
        round_id, sha256, _ = scores[-1]
        audit = self.host.submit_commitment(self.config.netuid, round_commitment(round_id, sha256), self.wallet)
        if audit.success:
            self.store.mark_published(round_id)
        log.info("round %d score hash %s committed: %s %s", round_id, sha256[:16], audit.success, audit.message)
        return audit.success

    def step(self) -> StepReport:
        finalized = self.host.finalized()
        report = StepReport(head=finalized)
        if self.snapshotter is not None:
            report.snapshots = self.snapshotter.step()
            self.record_next_open(finalized)
        for round_id in self.rounds_to_file(finalized):
            try:
                self.file_round(round_id)
            except SourceBehind as error:
                log.info("round %d waits for the source chain: %s", round_id, error)
                break
            report.filed.append(round_id)
        report.opened = self.open_ready()
        report.resolved = self.resolve_ready()
        report.audited = self.audit_ready()
        # Scoring reads the whole window, so it runs only when weights are due.
        if self.weights_due(finalized):
            report.table = self.score(finalized)
            report.weights_set = self.submit(finalized, report.table)
        self.publish_latest()
        return report


ROUND_TAG = b"pf-round:"

# What a weight set that failed for want of a connection says, rather than a chain refusal
# (rate limit, no permit) that repeats however often it is sent.
_CONNECTION_MESSAGES = ("connection", "timed out", "timeout", "subscription", "websocket", "unreachable")


def _retryable(message: str) -> bool:
    lowered = message.lower()
    return any(word in lowered for word in _CONNECTION_MESSAGES)


def round_commitment(round_id: int, sha256: str) -> dict[str, Any]:
    """The audit commitment: the score-table hash, then the round it scores."""
    tag = ROUND_TAG + str(round_id).encode()
    return {"fields": [{"Sha256": "0x" + sha256}, {f"Raw{len(tag)}": "0x" + tag.hex()}]}


def format_table(
    table: ScoreTable, labels: dict[str, str] | None = None, hide: frozenset[int] = frozenset()
) -> list[str]:
    """The score table as aligned text, highest weight first. `pool` names the pooling
    component (its lowest uid) for miners that share one; `hide` drops rows such as the
    owner's and the validators', which never commit."""
    names = labels or {}
    sizes: dict[int, int] = {}
    for m in table.miners:
        sizes[m.component] = sizes.get(m.component, 0) + 1
    lines = [
        f"window ending round {table.window_end}; baselines "
        + ", ".join(f"{k}={v}" for k, v in sorted(table.baselines.items())),
        f"{'uid':>4}  {'miner':<14} {'skill':>8} {'se':>7} {'cov':>5} {'rnds':>4} {'pool':>4} {'weight':>7}  status",
    ]
    rows = sorted((m for m in table.miners if m.uid not in hide), key=lambda m: (-m.weight, -m.skill, m.uid))
    for m in rows:
        se = f"{m.se:.4f}" if m.se != float("inf") else "inf"
        pool = str(m.component) if sizes[m.component] > 1 else "-"
        status = "ELIGIBLE" if m.eligible else (m.reason or "-")
        lines.append(
            f"{m.uid:>4}  {names.get(m.hotkey, m.hotkey[:12]):<14} {m.skill:>+8.4f} {se:>7} "
            f"{m.coverage:>5.2f} {m.rounds:>4} {pool:>4} {m.weight:>7.4f}  {status}"
        )
    if table.burned and table.owner_uid is not None:
        lines.append(f"no miner is eligible: owner uid {table.owner_uid} gets weight 1.0 and burns it (section 4.8)")
    lines.append(f"score table sha256 {table.sha256}")
    return lines
