"""The miner: forecast, seal, commit once per round, before the cutoff (MECHANISM.md 3.1).

No axon and no server. Each round the miner reads the instance set at O_r, asks its
strategy for one forecast per slot, packs the v1 payload bound to its hotkey and the
round, timelock-seals it to open one embargo after the cutoff, and publishes it with one
`set_commitment`. It never commits round r + 1 before C_r, since that would overwrite
round r, and it keeps inside the commitment size and space limits.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any

from . import codec, ss58
from .codec import Payload, Slot, SlotKind
from .host import HostChain
from .registry import LoadedRegistry
from .sealing import MAX_TIMELOCK_BYTES, Timelock, commitment_info, drand_round_at
from .source import SourceView, block_at_or_before
from .strategies import Strategy
from .targets import Slotted, TargetFamily, build_families, round_layout

# Each set_commitment consumes at least this much of the MaxSpace quota.
MIN_COMMIT_SPACE = 100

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

    def describe(self) -> list[str]:
        lines = [
            f"round {self.round_id}: {len(self.layout)} slots, plaintext {len(self.plaintext)} B,"
            f" sealed {len(self.encrypted)} B, opens at drand round {self.reveal_round}"
        ]
        for item, slot in zip(self.layout, self.slots, strict=True):
            lines.append(f"  [{item.slot:>3}] {item.family.id:<18} {item.instance.key:<28} {_show(slot)}")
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
    ) -> None:
        self.config = config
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

    def build(self, round_id: int, head: int) -> Built:
        """Forecast, pack and seal round `round_id` from what is known at host block `head`."""
        cutoff = self.schedule.cutoff(round_id)
        head_time = self.host.timestamp(head)
        source_open = block_at_or_before(self.source, self.host.timestamp(self.schedule.open(round_id)))
        source_now = block_at_or_before(self.source, head_time)
        layout = round_layout(self.families, self.source, source_open)
        slots = tuple(self._forecast(item, source_now) for item in layout)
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
        )

    def _forecast(self, item: Slotted, now: int) -> Slot:
        try:
            return self.strategy.forecast(item.family, self.source, item.instance, now)
        except (ArithmeticError, ValueError) as error:
            log.warning("abstaining on %s: %s", item.instance.key, error)
            return None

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
        round_id = self.schedule.round_for_block(head) if force else self.due(head)
        if round_id is None:
            return None
        built = self.build(round_id, head)
        for line in built.describe():
            log.info(line)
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
