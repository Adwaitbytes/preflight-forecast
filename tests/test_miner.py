from __future__ import annotations

import pytest

from forecast import codec, ss58
from forecast.admission import Opening, admit, open_commitment, timelock_field
from forecast.miner import Miner, MinerConfig
from forecast.sealing import drand_reveal_time
from forecast.sim.worlds import fake_hotkey
from forecast.source import block_at_or_before
from forecast.strategies import Persistence, Trend
from forecast.targets import build_families, round_layout

from .world import NETUID, Net, network

HOTKEY = fake_hotkey("t-miner")


def miner(net: Net, *, dry_run: bool = False, wallet: str | None = HOTKEY) -> Miner:
    net.host.register(HOTKEY, 2, fake_hotkey("t-miner-ck"))
    return Miner(
        MinerConfig(netuid=NETUID, hotkey=HOTKEY, loaded=net.loaded, dry_run=dry_run, lead_blocks=25),
        host=net.host,
        source=net.source,
        timelock=net.beacon,
        strategy=Trend(),
        wallet=wallet,
    )


def test_due_only_inside_the_lead_window_and_once_per_round() -> None:
    net = network()
    m = miner(net)
    cutoff = net.loaded.registry.schedule.cutoff(2)
    assert m.due(cutoff - 100) is None
    assert m.due(cutoff - 25) == 2
    assert m.due(cutoff - 2) is None  # too close to make it
    m.state.committed_round = 2
    assert m.due(cutoff - 10) is None


def test_a_committed_payload_passes_every_validator_check() -> None:
    net = network()
    m = miner(net)
    schedule = net.loaded.registry.schedule
    cutoff = schedule.cutoff(2)
    net.host.head_block = cutoff - 20
    built = m.step()
    assert built is not None and m.state.committed_round == 2
    assert m.step() is None  # never twice in a round
    [raw] = [c for c in net.host.commitments(NETUID, cutoff) if c.hotkey == HOTKEY]
    result = admit(
        [raw],
        registered=net.host.uids(NETUID, cutoff),
        open_block=schedule.open(2),
        cutoff_block=cutoff,
        cutoff_time=net.host.timestamp(cutoff),
        embargo_s=schedule.embargo_seconds(),
    )
    assert set(result.admitted) == {HOTKEY}
    sealed = result.admitted[HOTKEY]
    assert drand_reveal_time(sealed.reveal_round) >= net.host.timestamp(cutoff) + schedule.embargo_seconds() - 3
    # the validator, on its own, derives the same layout and opens it once drand has the round
    source_open = block_at_or_before(net.source, net.host.timestamp(schedule.open(2)))
    layout = round_layout(build_families(net.loaded.registry, frozenset({NETUID})), net.source, source_open)
    kinds = [item.family.kind for item in layout]
    early = open_commitment(sealed, round_id=2, netuid=NETUID, registry_hash=net.loaded.sha256, layout=kinds, k=5, timelock=net.beacon)
    assert early.status is Opening.NOT_READY
    net.host.head_block = cutoff + schedule.delta + 10
    opened = open_commitment(sealed, round_id=2, netuid=NETUID, registry_hash=net.loaded.sha256, layout=kinds, k=5, timelock=net.beacon)
    assert opened.status is Opening.OK and opened.payload is not None
    for got, sent in zip(opened.payload.slots, built.slots, strict=True):
        if isinstance(sent, codec.Quantiles):
            assert isinstance(got, codec.Quantiles)
            assert got.values == pytest.approx(sent.values, rel=1e-6)  # float32 on the wire
        elif isinstance(sent, codec.Prob):
            assert isinstance(got, codec.Prob) and got.p == pytest.approx(sent.p, abs=1e-4)
        else:
            assert got is None
    assert opened.payload.bind == codec.bind_tag(ss58.decode(HOTKEY), NETUID, 2, net.loaded.sha256)


def test_dry_run_builds_but_never_submits() -> None:
    net = network()
    m = miner(net, dry_run=True, wallet=None)
    net.host.head_block = net.loaded.registry.schedule.cutoff(2) - 900
    built = m.step(force=True)
    assert built is not None and built.round_id == 2
    assert all(c.hotkey != HOTKEY for c in net.host.published)
    assert any("slots" in line for line in built.describe())
    field = timelock_field(built.info["fields"])
    assert field == (built.encrypted, built.reveal_round)


def test_submitting_without_a_wallet_is_refused() -> None:
    net = network()
    m = miner(net, wallet=None)
    net.host.head_block = net.loaded.registry.schedule.cutoff(2) - 20
    with pytest.raises(RuntimeError):
        m.step()


def test_space_limit_is_respected() -> None:
    net = network()
    m = miner(net)
    net.host.max_space_bytes = 300  # less than one sealed payload
    net.host.head_block = net.loaded.registry.schedule.cutoff(2) - 20
    assert m.step() is None
    assert all(c.hotkey != HOTKEY for c in net.host.published)


def test_persistence_payload_is_the_validator_baseline() -> None:
    net = network()
    net.host.register(HOTKEY, 2, "ck")
    m = Miner(
        MinerConfig(netuid=NETUID, hotkey=HOTKEY, loaded=net.loaded, dry_run=True),
        host=net.host, source=net.source, timelock=net.beacon, strategy=Persistence(),
    )
    cutoff = net.loaded.registry.schedule.cutoff(3)
    built = m.build(3, cutoff)
    for item, slot in zip(built.layout, built.slots, strict=True):
        assert slot == item.family.reference(net.source, item.instance, cutoff)
