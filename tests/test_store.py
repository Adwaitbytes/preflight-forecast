from __future__ import annotations

from pathlib import Path

import pytest

from forecast.admission import Admission, Opened, Opening, Rejection, SealedCommitment
from forecast.codec import Payload, Prob, Quantiles, SlotKind
from forecast.engine import InstanceRecord
from forecast.store import NewInstance, Store, slot_from_json, slot_to_json
from forecast.targets.base import Instance


def filed(store: Store, round_id: int = 3) -> None:
    rec_q = InstanceRecord(round_id, 0, "burn", "sn1", SlotKind.QUANTILE, "log", round_id + 4, 0.5, Quantiles((1.0, 2.0)), None)
    rec_p = InstanceRecord(round_id, 1, "prune", "sn1/uid2/h", SlotKind.PROB, "identity", round_id + 12, None, Prob(0.1), None)
    store.save_round(
        round_id,
        cutoff_block=5_400,
        cutoff_time=1.0e9,
        source_open=3_600,
        source_cutoff=5_400,
        participants={"hk-a": (1, "ck-a"), "hk-b": (2, "ck-b")},
        admission=Admission(
            admitted={"hk-a": SealedCommitment("hk-a", 5_000, b"\x01\x02", 77)},
            rejected={"hk-b": Rejection.S2_OUTSIDE_WINDOW},
        ),
        commitment_blocks={"hk-a": 5_000, "hk-b": 10},
        instances=[
            NewInstance(rec_q, Instance("burn", "sn1", 1), 12_600),
            NewInstance(rec_p, Instance("prune", "sn1/uid2/h", 1, uid=2, hotkey="h", bucket=0), 27_000),
        ],
    )


def test_slots_round_trip_through_json() -> None:
    for slot in (None, Prob(0.25), Quantiles((0.1, 1e-300, 3.5e20))):
        assert slot_from_json(slot_to_json(slot)) == slot


def test_a_round_is_filed_whole_and_read_back(tmp_path: Path) -> None:
    store = Store(tmp_path / "v.sqlite")
    filed(store)
    assert store.last_round() == 3 and store.has_round(3) and not store.has_round(4)
    assert store.participants() == {3: frozenset({"hk-a", "hk-b"})}
    assert store.insider_coldkeys(3) == frozenset({"ck-a", "ck-b"})
    assert store.insider_coldkeys(3, through=9) == store.insider_coldkeys(3)
    assert store.insider_coldkeys(4, through=9) == frozenset()
    assert store.commitment_summary(3) == {"hk-a": "admitted", "hk-b": Rejection.S2_OUTSIDE_WINDOW.value}
    assert len(store.admitted_digests()) == 1
    records = store.records()
    assert [r.slot for r in records] == [0, 1] and records[0].b1 == Quantiles((1.0, 2.0))
    pending = store.unresolved()
    assert [p.resolve_block for p in pending] == [12_600, 27_000]
    assert pending[1].instance == Instance("prune", "sn1/uid2/h", 1, uid=2, hotkey="h", bucket=0)
    store.close()
    reopened = Store(tmp_path / "v.sqlite")
    assert reopened.last_round() == 3


def test_openings_and_resolutions() -> None:
    store = Store(":memory:")
    filed(store)
    [(round_id, sealed)] = store.sealed_to_open(max_attempts=3)
    assert round_id == 3 and sealed.encrypted == b"\x01\x02"
    store.save_opening(3, "hk-a", Opened(Opening.UNDECRYPTABLE), final=False)
    assert store.attempts(3, "hk-a") == 1 and store.sealed_to_open(3)
    payload = Payload(round=3, bind=b"\0" * 8, slots=(Quantiles((1.0, 2.0)), None))
    store.save_opening(3, "hk-a", Opened(Opening.OK, payload), final=True)
    assert store.sealed_to_open(3) == []
    assert store.forecasts() == {(3, "hk-a"): (Quantiles((1.0, 2.0)), None)}
    store.save_resolution(3, 0, 2.5, False)
    store.save_resolution(3, 1, None, False)
    records = store.records()
    assert records[0].truth == 2.5 and records[0].scorable
    assert records[1].truth is None and records[1].void and not records[1].scorable
    assert store.unresolved() == []


def test_failed_openings_stop_after_the_final_attempt() -> None:
    store = Store(":memory:")
    filed(store)
    store.save_opening(3, "hk-a", Opened(Opening.UNDECRYPTABLE), final=True)
    assert store.sealed_to_open(3) == [] and store.forecasts() == {}
    assert store.commitment_summary(3)["hk-a"] == Opening.UNDECRYPTABLE.value


def test_meta_pins_the_registry() -> None:
    store = Store(":memory:")
    store.check_meta("registry_sha256", "aa")
    store.check_meta("registry_sha256", "aa")
    with pytest.raises(ValueError):
        store.check_meta("registry_sha256", "bb")


def test_weights_log() -> None:
    store = Store(":memory:")
    assert store.last_weights_block() is None
    store.log_weights(100, "abc", {2: 0.5, 1: 0.5}, submitted=False)
    assert store.last_weights_block() is None
    store.log_weights(460, "abc", {1: 1.0}, submitted=True)
    assert store.last_weights_block() == 460
