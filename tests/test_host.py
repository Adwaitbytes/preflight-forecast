from __future__ import annotations

from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any

from forecast.host import BittensorHost, sha256_field
from forecast.sealing import commitment_info


def test_sha256_field() -> None:
    assert sha256_field(({"Sha256": "0xAB"},)) == "ab"
    assert sha256_field(({"Sha256": b"\xab"},)) == "ab"
    assert sha256_field(({"Raw4": "0x00"},)) is None


def _always(netuid: int) -> bool:
    return True


@dataclass
class FakeClient:
    """The slice of the SDK's blocking client BittensorHost touches."""

    calls: list[tuple[str, Any]] = field(default_factory=list[tuple[str, Any]])
    block: int = 1_000
    finalized_block: int = 990

    def __post_init__(self) -> None:
        self.subnets = SimpleNamespace(commit_reveal_enabled=_always)

    def query_map(self, item: Any, params: list[Any] | None = None, *, block: int | None = None) -> list[tuple[Any, Any]]:
        self.calls.append(("query_map", (item.name, params, block)))
        if item.name == "CommitmentOf":
            return [
                ("hk-a", {"block": 950, "deposit": 0, "info": commitment_info(b"\x01", 5)}),
                ("hk-owner", {"block": 10, "deposit": 0, "info": {"fields": [{"Sha256": "0x" + "cd" * 32}]}}),
                ("hk-bad", None),
            ]
        if item.name == "Uids":
            return [("hk-a", 3), ("hk-owner", 0)]
        raise AssertionError(item.name)

    def query(self, item: Any, params: list[Any] | None = None, *, block: int | None = None) -> Any:
        self.calls.append(("query", (item.name, params, block)))
        return {"SubnetOwnerHotkey": "hk-owner", "UsedSpaceOf": {"last_epoch": 1, "used_space": 300}, "MaxSpace": 3_100}[item.name]

    def query_batch(self, item: Any, param_sets: list[list[Any]], *, block: int | None = None) -> list[Any]:
        return [f"ck-{p[0]}" for p in param_sets]

    def submit_call(self, call: Any, wallet: Any, **kwargs: Any) -> Any:
        self.calls.append(("submit_call", (call, kwargs)))
        return SimpleNamespace(success=True, message="ok", error=None)

    def execute(self, intent: Any, wallet: Any, **kwargs: Any) -> Any:
        self.calls.append(("execute", intent))
        return SimpleNamespace(success=False, message="", error="RateLimit")


def test_reads_are_pinned_and_decoded() -> None:
    client = FakeClient()
    host = BittensorHost(client)
    commits = host.commitments(7, 900)
    assert [c.hotkey for c in commits] == ["hk-a", "hk-owner"]
    assert commits[0].block == 950 and commits[0].fields == tuple(commitment_info(b"\x01", 5)["fields"])
    assert ("query_map", ("CommitmentOf", [7], 900)) in client.calls
    assert host.uids(7, 900) == {"hk-a": 3, "hk-owner": 0}
    assert host.coldkeys(["hk-a"], 900) == {"hk-a": "ck-hk-a"}
    assert host.coldkeys([], 900) == {}
    assert host.registry_hash(7, 900) == "cd" * 32
    assert host.used_space(7, "hk-a") == 300 and host.max_space() == 3_100
    assert host.head() == 1_000 and host.finalized() == 990 and host.commit_reveal_enabled(7)


def test_commit_is_hotkey_signed_set_commitment() -> None:
    client = FakeClient()
    result = BittensorHost(client).submit_commitment(7, commitment_info(b"\x01", 5), wallet="w")
    assert result.success
    call, kwargs = next(v for k, v in client.calls if k == "submit_call")
    assert kwargs == {"signer": "hotkey"}
    assert (call.module, call.function) == ("Commitments", "set_commitment")
    assert call.params == {"netuid": 7, "info": commitment_info(b"\x01", 5)}


def test_weights_go_through_the_set_weights_intent() -> None:
    import bittensor as bt

    client = FakeClient()
    result = BittensorHost(client).set_weights(7, [1, 2], [0.25, 0.75], 1, wallet="w")
    assert not result.success and result.message == "RateLimit"
    intent = next(v for k, v in client.calls if k == "execute")
    assert isinstance(intent, bt.SetWeights)
    assert (intent.netuid, intent.uids, intent.weights, intent.version_key) == (7, [1, 2], [0.25, 0.75], 1)
