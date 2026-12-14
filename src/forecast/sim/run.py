"""The end-to-end simulation: real `Miner`s and a real `Validator` against fake chain and
drand, on replayed mainnet state or a synthetic world.

Nothing is stubbed between the actors and the mechanism. Miners build, bind and seal
payloads and publish them through the host; the validator snapshots at each cutoff, runs
S1 to S6, opens the payloads when the fake drand round comes out, checks V1 and V2,
resolves truth from the source view, scores, and sets weights through the host. Only the
chain and the beacon are fakes.
"""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from ..admission import RawCommitment
from ..engine import ScoreTable
from ..miner import Miner, MinerConfig
from ..registry import LoadedRegistry, Registry, load_registry, parse_registry
from ..source import SourceView
from ..store import Store
from ..strategies import LagCopy, Persistence, Strategy, Trend
from ..targets import build_families
from ..validator import Validator, ValidatorConfig
from .actors import Informed, Jitter, PointGuess
from .fakes import BlockClock, FakeBeacon, FakeHost
from .worlds import ClockedSource, ParquetSource, SyntheticSource, fake_hotkey

HOST_NETUID = 999
# Any fixed origin works; it only has to put drand rounds after drand's own genesis.
CLOCK = BlockClock(genesis_time=1_700_000_000.0)
LEAD = 20  # miners commit this many blocks before the cutoff


@dataclass
class Actor:
    name: str
    role: str
    hotkey: str
    coldkey: str
    uid: int
    miner: Miner | None = None
    late: bool = False
    replays: str | None = None  # hotkey whose ciphertext it copies in the same round


@dataclass
class SimResult:
    source: str
    rounds: tuple[int, int]
    table: ScoreTable
    actors: list[Actor]
    outcomes: dict[str, Counter[str]]
    registry_check: str | None
    replay_sha256: str | None
    weights_set: int
    notes: list[str] = field(default_factory=list[str])

    def labels(self) -> dict[str, str]:
        return {a.hotkey: a.name for a in self.actors}


def _quiet(_line: str) -> None:
    return None


def sim_registry(base: Registry, genesis: int, history_days: float) -> LoadedRegistry:
    """The testnet registry with a genesis inside the replayed data and a history that fits
    in it. Re-serialised, so its hash is a real hash of real bytes."""
    data = base.model_dump(mode="json")
    data.update(genesis_block=genesis, history_days=history_days, name=f"{base.name} (simulation)")
    return parse_registry(json.dumps(data, sort_keys=True, indent=2).encode())


def build_world(data_dir: Path | None, synthetic: bool, days: float) -> tuple[SourceView, int, int, str]:
    if not synthetic and data_dir is not None and data_dir.is_dir():
        try:
            world = ParquetSource(data_dir, clock=CLOCK)
        except FileNotFoundError:
            pass
        else:
            lo, hi = world.contiguous_range()
            return world, lo, hi, f"mainnet snapshots from {data_dir} (blocks {lo:,} to {hi:,})"
    start = 9_000_000
    end = start + round(days * 7_200)
    world = SyntheticSource(clock=CLOCK, start=start, end=end)
    return world, start, end, f"synthetic world, seed 7 (blocks {start:,} to {end:,})"


def run(
    *,
    registry_path: Path,
    data_dir: Path | None,
    synthetic: bool = False,
    synthetic_days: float = 18.0,
    warmup_days: float = 4.0,
    max_rounds: int | None = None,
    without_informed: bool = False,
    progress: Callable[[str], None] | None = None,
) -> SimResult:
    say: Callable[[str], None] = progress or _quiet
    world, lo, hi, source_name = build_world(data_dir, synthetic, synthetic_days)
    base = load_registry(registry_path).registry
    # Cutoffs fall halfway between the 900-block snapshots, so a miner committing LEAD
    # blocks early sees the same cached state as the validator at the cutoff, as it would
    # on a live chain, where the gap is a few minutes rather than a snapshot.
    genesis = lo + round(warmup_days * 7_200) + 450
    loaded = sim_registry(base, genesis, history_days=warmup_days)
    registry = loaded.registry
    schedule = registry.schedule
    shortest = min(spec.horizon_s for spec in registry.enabled) / registry.block_seconds
    last_round = (hi - round(shortest) - registry.finality_blocks - genesis) // registry.delta_blocks
    if max_rounds is not None:
        last_round = min(last_round, max_rounds)
    if last_round < 2:
        raise ValueError(f"the data ({lo:,} to {hi:,}) is too short for a simulation")

    host = FakeHost(netuid=HOST_NETUID, clock=CLOCK, head_block=genesis)
    beacon = FakeBeacon(now=lambda: host.timestamp(host.head_block))
    source = ClockedSource(world, now=lambda: host.head_block)

    owner = Actor("owner", "subnet owner", fake_hotkey("owner"), fake_hotkey("owner-ck"), 0)
    validator_actor = Actor("validator", "validator", fake_hotkey("val"), fake_hotkey("val-ck"), 1)
    sybil_coldkey = fake_hotkey("sybil-ck")
    specs: list[tuple[str, str, str]] = [
        ("informed", "honest, has a real edge", fake_hotkey("ck", "informed")),
        ("informed-b", "honest, a smaller edge", fake_hotkey("ck", "informed-b")),
        ("trend", "honest, reference model", fake_hotkey("ck", "trend")),
        ("persistence", "copies the baseline", fake_hotkey("ck", "persistence")),
        ("lazy", "point guess, skips prunes", fake_hotkey("ck", "lazy")),
        ("lag-copier", "copies informed, lagged", fake_hotkey("ck", "lag")),
        ("replayer", "replays informed's bytes", fake_hotkey("ck", "replay")),
        ("sybil-1", "sybil variant", sybil_coldkey),
        ("sybil-2", "sybil variant", sybil_coldkey),
        ("sybil-3", "sybil variant", sybil_coldkey),
        ("late", "commits after cutoff", fake_hotkey("ck", "late")),
    ]
    if without_informed:
        # Nobody has an edge: the copiers have nothing worth copying either.
        specs = [s for s in specs if not s[0].startswith("informed") and s[0] not in ("lag-copier", "replayer")]
    actors = [owner, validator_actor] + [
        Actor(name, role, fake_hotkey("hk", name), ck, uid)
        for uid, (name, role, ck) in enumerate(specs, start=2)
    ]
    for actor in actors:
        host.register(actor.hotkey, actor.uid, actor.coldkey, block=0)
    host.owner = owner.hotkey
    # The owner publishes the registry hash in plaintext (TESTNET.md step 7).
    host.published.append(RawCommitment(owner.hotkey, 1, ({"Sha256": "0x" + loaded.hex},)))
    by_name = {a.name: a for a in actors}

    def strategy_for(actor: Actor) -> Strategy:
        match actor.name:
            case "informed":
                return Informed(registry, seed=11)
            case "informed-b":
                return Informed(registry, seed=12, noise=0.9)
            case "trend" | "late":
                return Trend()
            case "persistence" | "replayer":
                return Persistence()
            case "lazy":
                return PointGuess()
            case "lag-copier":
                return LagCopy(
                    by_name["informed"].hotkey,
                    registry=registry,
                    families=build_families(registry, frozenset({HOST_NETUID})),
                    host=host,
                    netuid=HOST_NETUID,
                    timelock=beacon,
                )
            case _:
                return Jitter(seed=actor.uid)

    for actor in actors[2:]:
        config = MinerConfig(netuid=HOST_NETUID, hotkey=actor.hotkey, loaded=loaded, lead_blocks=LEAD + 5)
        actor.miner = Miner(
            config, host=host, source=source, timelock=beacon, strategy=strategy_for(actor), wallet=actor.hotkey
        )
        actor.late = actor.name == "late"
        actor.replays = by_name["informed"].hotkey if actor.name == "replayer" else None

    validator = Validator(
        ValidatorConfig(
            netuid=HOST_NETUID,
            loaded=loaded,
            weights_interval=registry.delta_blocks,
            commit_score_hash=False,
            backfill_rounds=10 * last_round,
        ),
        host=host,
        source=source,
        timelock=beacon,
        store=Store(":memory:"),
        wallet=validator_actor.hotkey,
    )
    registry_check = validator.check_registry(genesis)

    table: ScoreTable | None = None
    weights_set = 0
    for round_id in range(1, last_round + 1):
        cutoff = schedule.cutoff(round_id)
        host.head_block = cutoff - LEAD
        for actor in actors[2:]:
            if actor.miner is None or actor.late or actor.replays is not None:
                continue
            actor.miner.step()
        host.head_block = cutoff - LEAD + 2
        for actor in actors[2:]:
            if actor.replays is None:
                continue
            original = next(
                (c for c in host.commitments(HOST_NETUID, host.head_block) if c.hotkey == actor.replays),
                None,
            )
            if original is not None and original.block > schedule.open(round_id):
                host.submit_commitment(HOST_NETUID, {"fields": list(original.fields)}, actor.hotkey)
        host.head_block = cutoff  # sent at the cutoff block, so it lands in C_r + 1
        for actor in actors[2:]:
            if actor.late and actor.miner is not None:
                actor.miner.step(force=True)
        host.head_block = cutoff + 30
        report = validator.step()
        table = report.table
        weights_set += report.weights_set
        say(
            f"round {round_id:>3}/{last_round}: filed {report.filed}, opened {report.opened or '{}'},"
            f" resolved {report.resolved}"
        )

    # Let every remaining horizon close, then score once more.
    host.head_block = min(hi, schedule.cutoff(last_round) + round(max(s.horizon_s for s in registry.enabled) / 12) + 64)
    final = validator.step()
    table = final.table
    weights_set += final.weights_set
    assert table is not None

    outcomes: dict[str, Counter[str]] = {}
    for round_id in range(1, last_round + 1):
        for hotkey, status in validator.store.commitment_summary(round_id).items():
            outcomes.setdefault(hotkey, Counter())[status] += 1

    # A second validator, starting from an empty store, must reach the same table.
    replay = Validator(
        ValidatorConfig(netuid=HOST_NETUID, loaded=loaded, dry_run=True, backfill_rounds=10 * last_round),
        host=host,
        source=source,
        timelock=beacon,
        store=Store(":memory:"),
    )
    replay_table = replay.step().table
    return SimResult(
        source=source_name,
        rounds=(1, last_round),
        table=table,
        actors=actors,
        outcomes=outcomes,
        registry_check=registry_check,
        replay_sha256=replay_table.sha256 if replay_table is not None else None,
        weights_set=weights_set,
    )
