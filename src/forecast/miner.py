"""The miner: forecast, seal, commit once per round, before the cutoff (MECHANISM.md 3.1).

No axon and no server. Each round the miner reads the instance set at O_r, asks its
strategy for one forecast per slot, packs the v1 payload bound to its hotkey and the
round, timelock-seals it to open one embargo after the cutoff, and publishes it with one
`set_commitment`. It never commits round r + 1 before C_r, since that would overwrite
round r, and it keeps inside the commitment size and space limits.

It commits every round even when the source cannot answer everything. A slot the strategy
cannot compute (a read failed, or history is missing) falls back to the family baseline
B1, then to the family's warm-up forecast from current state alone, and abstains only
when all three fail; every fallback is counted and logged. With a `Snapshotter` it also
records the source state its features will read later, so a lite node is enough
(snapshots.py), and it maps each round's open to a source block as soon as the open
passes, while that block is still inside the lite node's window.

A dropped connection or a sleeping host can miss that moment. The instance set is the
validators', drawn from state at the exact open block, so the miner keeps asking for that
block (the live node usually still holds it, snapshots.py `reach`) at every poll until
`LAST_CHANCE_BLOCKS` before the cutoff. Only then does it settle for the nearest recorded
state at most `OPEN_TOLERANCE_BLOCKS` before the open, draw the set from it with the same
rule, and commit the public baseline B1 in every slot: the set rarely changes within a few
minutes, and if it did, B1 on a shifted slot costs less than a missed round.
"""

from __future__ import annotations

import logging
import math
import time
from collections.abc import Callable
from contextlib import AbstractContextManager, nullcontext
from dataclasses import dataclass, field
from typing import Any

from . import codec, ss58
from .codec import Payload, Slot, SlotKind
from .host import HostChain
from .registry import LoadedRegistry
from .sealing import MAX_TIMELOCK_BYTES, Timelock, commitment_info, drand_round_at
from .snapshots import (
    NO_NETUID,
    SUBNETS,
    SnapshotSource,
    Snapshotter,
    SourceBehind,
    StatePruned,
    grid_blocks,
)
from .source import SourceView, block_at_or_before
from .strategies import Strategy
from .targets import Instance, Slotted, TargetFamily, build_families, round_layout
from .targets.base import SNAPSHOT_GRID

# Each set_commitment consumes at least this much of the MaxSpace quota.
MIN_COMMIT_SPACE = 100
# Seconds of the time left before the cutoff kept for sealing and submitting.
SUBMIT_MARGIN_S = 30.0
# A round whose open state is still unreadable this many blocks (plus the safety blocks)
# before its cutoff is built from the nearest recorded state instead.
LAST_CHANCE_BLOCKS = 10
# How far before the open that nearest recorded state may be: under ten minutes of chain.
OPEN_TOLERANCE_BLOCKS = 50

# Where a slot's forecast came from.
STRATEGY = "strategy"
BASELINE = "baseline"
WARMUP = "warm-up"
ABSTAIN = "abstain"

log = logging.getLogger("forecast.miner")


@dataclass(frozen=True)
class MinerConfig:
    netuid: int
    hotkey: str
    loaded: LoadedRegistry
    dry_run: bool = False
    # Commit once the head is this close to the cutoff: later means more information.
    lead_blocks: int = 25
    # Never start a commit with fewer blocks than this left: it might land after C_r.
    safety_blocks: int = 3
    # Fill a slot the strategy leaves empty with the baseline, then the warm-up forecast.
    # Off for the deliberate bad miners, whose abstentions are the point.
    fill_gaps: bool = True


@dataclass(frozen=True)
class Built:
    round_id: int
    cutoff: int
    layout: list[Slotted]
    slots: tuple[Slot, ...]
    plaintext: bytes
    encrypted: bytes
    reveal_round: int
    info: dict[str, Any]
    origins: tuple[str, ...] = ()
    # Drawn from recorded state near the open rather than at it: B1 in every slot.
    approximate: bool = False

    def counts(self) -> dict[str, int]:
        """Slots per origin: strategy, baseline, warm-up, abstain."""
        out = {STRATEGY: 0, BASELINE: 0, WARMUP: 0, ABSTAIN: 0}
        for origin in self.origins:
            out[origin] += 1
        return out

    def describe(self) -> list[str]:
        counts = ", ".join(f"{n} {name}" for name, n in self.counts().items())
        lines = [
            f"round {self.round_id}: {len(self.layout)} slots ({counts}), plaintext {len(self.plaintext)} B,"
            f" sealed {len(self.encrypted)} B, opens at drand round {self.reveal_round}"
            + (", layout from state near the open" if self.approximate else "")
        ]
        origins = self.origins or (STRATEGY,) * len(self.slots)
        for item, slot, origin in zip(self.layout, self.slots, origins, strict=True):
            lines.append(
                f"  [{item.slot:>3}] {item.family.id:<18} {item.instance.key:<28} {_show(slot):<40} {origin}"
            )
        return lines


def _show(slot: Slot) -> str:
    if slot is None:
        return "abstain"
    if isinstance(slot, codec.Prob):
        return f"p={slot.p:.3f}"
    return "q=" + ", ".join(f"{v:.6g}" for v in slot.values)


@dataclass
class MinerState:
    committed_round: int | None = None
    history: list[tuple[int, str]] = field(default_factory=list[tuple[int, str]])


class FeatureRecorder:
    """What a miner's features read later, recorded on the snapshot grid as the head passes:
    every family's instance set, which reads the subnet map (burns, pool TAO, fill) and the
    neuron table of every subnet a prune family draws from. The validator records those
    tables only at the round grid; the 1-day incentive change and the prune model's
    training rows read them one grid step apart, which a source with the grid step as its
    `tolerance` then always finds."""

    def __init__(self, families: list[TargetFamily], every: int = SNAPSHOT_GRID) -> None:
        self.families = families
        self.every = every

    def snapshot_blocks(self, low: int, high: int) -> list[int]:
        return grid_blocks(low, high, self.every)

    def record(self, view: SourceView, block: int) -> None:
        for family in self.families:
            family.instances(view, block)


def miner_snapshotter(source: SnapshotSource, families: list[TargetFamily]) -> Snapshotter:
    """The families' own due points (so the baselines find their history) and the features'."""
    return Snapshotter(source, [*families, FeatureRecorder(families)])


class Miner:
    def __init__(
        self,
        config: MinerConfig,
        *,
        host: HostChain,
        source: SourceView,
        timelock: Timelock,
        strategy: Strategy,
        wallet: Any | None = None,
        families: list[TargetFamily] | None = None,
        snapshotter: Snapshotter | None = None,
        clock: Callable[[], float] = time.monotonic,
        progress: Callable[[], None] = lambda: None,
    ) -> None:
        self.config = config
        # Called after each slot and each preparation stage: a watchdog's heartbeat.
        self.progress = progress
        self.host = host
        self.source = source
        self.timelock = timelock
        self.strategy = strategy
        self.wallet = wallet
        self.registry = config.loaded.registry
        self.schedule = self.registry.schedule
        self.families = families or build_families(self.registry, frozenset({config.netuid}))
        self.public_key = ss58.decode(config.hotkey)
        self.state = MinerState()
        self.snapshotter = snapshotter
        self.clock = clock
        # Source block of each round's open, mapped while it was inside the source window.
        self._opens: dict[int, int] = {}

    def prepare(self, head: int) -> None:
        """Record due snapshots, and map the current round's open to a source block and
        read its instance set while that state is still near the source head. Failures
        are logged and retried at the next poll; they never stop a commit on their own."""
        if self.snapshotter is not None:
            try:
                # A backfill point costs minutes of reads: none while a commit is due.
                self.snapshotter.step(backfill=self.due(head) is None)
            except Exception as error:  # a lite node read failed: the next poll records it
                log.warning("snapshot recording failed, retrying next poll: %s: %s", type(error).__name__, error)
            self.progress()
        round_id = self.schedule.round_for_block(head)
        if round_id is None or round_id in self._opens:
            return
        try:
            self._source_open(round_id)
        except SourceBehind:
            return
        except Exception as error:  # retried next poll; build() reports it if it persists
            log.warning("round %d: open not mapped yet: %s: %s", round_id, type(error).__name__, error)

    def _source_open(self, round_id: int) -> int:
        if round_id not in self._opens:
            source_open = block_at_or_before(self.source, self.host.timestamp(self.schedule.open(round_id)))
            with self._exact():
                if not self.source.subnets(source_open):
                    # An empty instance set would not match the validators' layout.
                    raise StatePruned(f"no source state recorded at the open, block {source_open}")
                round_layout(self.families, self.source, source_open)  # records the instance set
            self._opens = {r: b for r, b in self._opens.items() if r >= round_id - 4}
            self._opens[round_id] = source_open
        return self._opens[round_id]

    def _exact(self) -> AbstractContextManager[None]:
        return self.source.exact() if isinstance(self.source, SnapshotSource) else nullcontext()

    def _near_open_layout(self, round_id: int) -> list[Slotted]:
        """The instance set drawn by the validators' rule from the newest recorded state at
        most `OPEN_TOLERANCE_BLOCKS` before the open. Raises `StatePruned` when there is none."""
        source = self.source
        if not isinstance(source, SnapshotSource):
            raise StatePruned("no snapshot set to find state near the open in")
        open_time = self.host.timestamp(self.schedule.open(round_id))
        try:
            estimate = block_at_or_before(source, open_time)
        except StatePruned:
            # No block time recorded that far back: count back from the head at the block
            # time. The tolerance absorbs the drift of a few hours of block times.
            head = source.head()
            estimate = head - math.ceil((source.timestamp(head) - open_time) / self.registry.block_seconds)
        near = source.snapshots.get_at_or_before(SUBNETS, NO_NETUID, estimate, estimate - OPEN_TOLERANCE_BLOCKS)
        if near is None:
            raise StatePruned(
                f"no source state recorded within {OPEN_TOLERANCE_BLOCKS} blocks before the open, block {estimate}"
            )
        with source.within(OPEN_TOLERANCE_BLOCKS):
            layout = round_layout(self.families, source, near[0])
        if not layout:
            raise StatePruned(f"the state recorded at block {near[0]} draws no instances")
        log.warning(
            "round %d: open state at block %d unreadable; instance set drawn from recorded block %d instead",
            round_id, estimate, near[0],
        )
        return layout

    def _source_now(self, head_time: float) -> int:
        try:
            return block_at_or_before(self.source, head_time)
        except SourceBehind:
            # The source's finalized head trails the host head by a few blocks: use it.
            return self.source.head()

    def build(self, round_id: int, head: int, *, deadline: float = math.inf, near_open: bool = False) -> Built:
        """Forecast, pack and seal round `round_id` from what is known at host block `head`.
        Slots still to compute at `deadline` (a `clock` reading) skip the strategy. With
        `near_open` the instance set comes from recorded state near the open and every
        slot of a gap-filling miner carries B1."""
        cutoff = self.schedule.cutoff(round_id)
        head_time = self.host.timestamp(head)
        if near_open:
            layout = self._near_open_layout(round_id)
        else:
            source_open = self._source_open(round_id)
            with self._exact():
                layout = round_layout(self.families, self.source, source_open)
        source_now = self._source_now(head_time)
        baseline_only = near_open and self.config.fill_gaps
        forecasts: list[tuple[Slot, str]] = []
        for item in layout:
            forecasts.append(self._forecast(item, source_now, deadline, baseline_only=baseline_only))
            self.progress()
        slots = tuple(slot for slot, _ in forecasts)
        origins = tuple(origin for _, origin in forecasts)
        bind = codec.bind_tag(self.public_key, self.config.netuid, round_id, self.config.loaded.sha256)
        kinds: list[SlotKind] = [item.family.kind for item in layout]
        plaintext = codec.encode(Payload(round=round_id, bind=bind, slots=slots), kinds, self.registry.k)
        cutoff_estimate = head_time + (cutoff - head) * self.registry.block_seconds
        reveal_round = drand_round_at(cutoff_estimate + self.schedule.embargo_seconds())
        encrypted = self.timelock.seal(plaintext, reveal_round)
        if len(encrypted) > MAX_TIMELOCK_BYTES:
            raise ValueError(
                f"sealed payload is {len(encrypted)} B, over the {MAX_TIMELOCK_BYTES} B cap:"
                " the registry holds too many slots for one field"
            )
        return Built(
            round_id=round_id,
            cutoff=cutoff,
            layout=layout,
            slots=slots,
            plaintext=plaintext,
            encrypted=encrypted,
            reveal_round=reveal_round,
            info=commitment_info(encrypted, reveal_round),
            origins=origins,
            approximate=near_open,
        )

    def _strategy_slot(self, item: Slotted, now: int, deadline: float) -> Slot:
        if self.clock() >= deadline:
            log.warning("%s: build time is up, skipping the strategy", item.instance.key)
            return None
        try:
            return self.strategy.forecast(item.family, self.source, item.instance, now)
        except Exception as error:  # the round must still commit: this slot falls back
            log.warning("%s: strategy failed (%s: %s)", item.instance.key, type(error).__name__, error)
            return None

    def _forecast(self, item: Slotted, now: int, deadline: float, *, baseline_only: bool = False) -> tuple[Slot, str]:
        """The slot and where it came from. Any failure of the strategy (a source read
        refused, history missing) falls through to the baseline and then the warm-up."""
        family, instance = item.family, item.instance
        if not baseline_only:
            slot = self._strategy_slot(item, now, deadline)
            if slot is not None:
                return slot, STRATEGY
        if not self.config.fill_gaps:
            return None, ABSTAIN
        fallbacks: tuple[tuple[str, Callable[[SourceView, Instance, int], Slot]], ...] = (
            (BASELINE, family.reference),
            (WARMUP, family.warmup),
        )
        for origin, fallback in fallbacks:
            try:
                slot = fallback(self.source, instance, now)
            except Exception as error:  # try the next, cheaper fallback
                log.warning("%s: %s failed (%s: %s)", instance.key, origin, type(error).__name__, error)
                continue
            if slot is not None:
                return slot, origin
        log.warning("%s: no strategy, baseline or warm-up forecast; abstaining", instance.key)
        return None, ABSTAIN

    def due(self, head: int) -> int | None:
        """The round to commit now, or None to wait. Never a round already committed, and
        never one whose cutoff is too close to make."""
        round_id = self.schedule.round_for_block(head)
        if round_id is None or round_id == self.state.committed_round:
            return None
        left = self.schedule.cutoff(round_id) - head
        if left < self.config.safety_blocks:
            return None
        if left > self.config.lead_blocks:
            return None
        return round_id

    def _build_near_open(self, round_id: int, head: int, deadline: float, why: StatePruned) -> Built | None:
        """The exact open is unreadable. Before the last chance, wait for the next poll to
        ask again; at it, build on the nearest recorded state rather than skip the round."""
        left = self.schedule.cutoff(round_id) - head
        last_chance = self.config.safety_blocks + LAST_CHANCE_BLOCKS
        if left > last_chance:
            log.warning(
                "round %d: open state not readable yet (%s); asking again each poll until %d blocks before the cutoff",
                round_id, why, last_chance,
            )
            return None
        try:
            return self.build(round_id, head, deadline=deadline, near_open=True)
        except StatePruned as error:
            log.error(
                "round %d: the open was never recorded and is unreadable (%s), and %s; skipping this round",
                round_id, why, error,
            )
        except Exception:  # nothing left to try before the cutoff
            log.exception("round %d: could not build a payload near the open; skipping this round", round_id)
        return None

    def _has_space(self, size: int) -> bool:
        used = self.host.used_space(self.config.netuid, self.config.hotkey)
        cap = self.host.max_space()
        if used is None or cap is None:
            return True
        cost = max(MIN_COMMIT_SPACE, size)
        if used + cost > cap:
            log.warning("skipping: %d B used of %d B this epoch, the commit needs %d B", used, cap, cost)
            return False
        return True

    def step(self, *, force: bool = False) -> Built | None:
        """One pass. `force` builds the current round regardless of the lead window,
        which is what a dry run wants."""
        head = self.host.head()
        self.prepare(head)
        round_id = self.schedule.round_for_block(head) if force else self.due(head)
        if round_id is None:
            return None
        deadline = math.inf
        if not force:
            left_s = (self.schedule.cutoff(round_id) - head - self.config.safety_blocks) * self.registry.block_seconds
            deadline = self.clock() + max(0.0, left_s - SUBMIT_MARGIN_S)
        try:
            built = self.build(round_id, head, deadline=deadline)
        except SourceBehind as error:
            log.info("round %d: waiting for the source chain to reach the open: %s", round_id, error)
            return None
        except StatePruned as error:
            built = self._build_near_open(round_id, head, deadline, error)
            if built is None:
                return None
        except Exception:  # retried at the next poll while the round is still open
            log.exception("round %d: could not build a payload; retrying next poll", round_id)
            return None
        for line in built.describe():
            log.info(line)
        counts = built.counts()
        if counts[BASELINE] or counts[WARMUP] or counts[ABSTAIN]:
            log.warning(
                "round %d: %d of %d slots fell back (%d baseline, %d warm-up, %d abstain)",
                round_id, len(built.slots) - counts[STRATEGY], len(built.slots),
                counts[BASELINE], counts[WARMUP], counts[ABSTAIN],
            )
        if self.config.dry_run:
            log.info("dry run: not submitting. info=%s", _short_info(built.info))
            return built
        if not self._has_space(len(built.encrypted)):
            return None
        if self.wallet is None:
            raise RuntimeError("a wallet is needed to submit; use --dry-run without one")
        result = self.host.submit_commitment(self.config.netuid, built.info, self.wallet)
        if result.success:
            self.state.committed_round = round_id
            self.state.history.append((round_id, "committed"))
            log.info("committed round %d at head %d: %s", round_id, head, result.message)
        else:
            log.error("commit for round %d failed: %s", round_id, result.message)
        return built


def _short_info(info: dict[str, Any]) -> str:
    field_value = info["fields"][0]["TimelockEncrypted"]
    hex_value: str = field_value["encrypted"]
    return f"TimelockEncrypted(encrypted={hex_value[:18]}...({(len(hex_value) - 2) // 2} B), reveal_round={field_value['reveal_round']})"
