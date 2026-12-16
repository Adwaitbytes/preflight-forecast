"""The host chain, where the subnet lives: commitments, UIDs, owners and weights.

`HostChain` is the narrow surface the miner and validator need, so the simulator and the
tests can stand in a fake. `BittensorHost` is the live one, on the SDK's blocking client;
every call it makes was checked against bittensor 11.3:

- `bt.calls.Commitments.set_commitment(netuid, info)` + `client.submit_call(call, wallet,
  signer="hotkey")` publishes a commitment;
- `client.query_map(storage.Commitments.CommitmentOf, [netuid], block=b)` reads them all
  at a block, including from an archive node;
- `bt.SetWeights(netuid, uids, weights, version_key)` through `client.execute` sets
  weights, and sends a drand-timelocked commit by itself when the subnet runs
  commit-reveal.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Protocol

from .admission import RawCommitment


@dataclass(frozen=True)
class Submitted:
    success: bool
    message: str


class HostChain(Protocol):
    def head(self) -> int: ...

    def finalized(self) -> int: ...

    def timestamp(self, block: int) -> float: ...

    def commitments(self, netuid: int, block: int) -> list[RawCommitment]: ...

    def uids(self, netuid: int, block: int) -> dict[str, int]: ...

    def coldkeys(self, hotkeys: Sequence[str], block: int) -> dict[str, str]: ...

    def owner_hotkey(self, netuid: int, block: int) -> str | None: ...

    def registry_hash(self, netuid: int, block: int) -> str | None:
        """The registry SHA-256 the owner hotkey committed in plaintext, if any."""
        ...

    def used_space(self, netuid: int, hotkey: str) -> int | None:
        """Bytes this hotkey has committed in the current epoch window, if known."""
        ...

    def max_space(self) -> int | None: ...

    def commit_reveal_enabled(self, netuid: int) -> bool: ...

    def last_update(self, netuid: int, hotkey: str) -> int | None:
        """The block of this hotkey's last weight set or commit on the subnet (commit-reveal
        bumps it at commit time), or None when it holds no UID."""
        ...

    def submit_commitment(self, netuid: int, info: Mapping[str, Any], wallet: Any) -> Submitted: ...

    def set_weights(
        self, netuid: int, uids: Sequence[int], weights: Sequence[float], version_key: int, wallet: Any
    ) -> Submitted: ...


def sha256_field(fields: Sequence[Any]) -> str | None:
    """The hex of a plaintext Sha256 field, which is how the owner publishes the registry
    hash and validators their score-table hash."""
    for entry in fields:
        if isinstance(entry, dict) and "Sha256" in entry:
            value: Any = entry["Sha256"]
            if isinstance(value, str):
                return value.removeprefix("0x").lower()
            if isinstance(value, bytes | bytearray):
                return bytes(value).hex()
    return None


def round_field(fields: Sequence[Any], tag: bytes = b"pf-round:") -> int | None:
    """The round number a validator's audit commitment names in its Raw field, if any."""
    for entry in fields:
        if not isinstance(entry, dict):
            continue
        for variant, value in entry.items():
            if not str(variant).startswith("Raw") or not isinstance(value, str | bytes | bytearray):
                continue
            try:
                raw = bytes.fromhex(value.removeprefix("0x")) if isinstance(value, str) else bytes(value)
            except ValueError:
                continue
            if raw.startswith(tag) and raw[len(tag) :].isdigit():
                return int(raw[len(tag) :])
    return None


class BittensorHost:
    """The live host chain. Reads are pinned to a block; writes need a wallet."""

    def __init__(self, client: Any) -> None:
        self._client = client

    def head(self) -> int:
        return int(self._client.block)

    def finalized(self) -> int:
        return int(self._client.finalized_block)

    def timestamp(self, block: int) -> float:
        return float(self._client.timestamp(block).timestamp())

    def commitments(self, netuid: int, block: int) -> list[RawCommitment]:
        import bittensor as bt

        rows = self._client.query_map(bt.storage.Commitments.CommitmentOf, [netuid], block=block)
        out: list[RawCommitment] = []
        for hotkey, record in rows:
            if not isinstance(record, dict):
                continue
            info: Any = record.get("info") or {}
            fields: Any = info.get("fields") or []
            out.append(RawCommitment(str(hotkey), int(record.get("block") or 0), tuple(fields)))
        return out

    def uids(self, netuid: int, block: int) -> dict[str, int]:
        import bittensor as bt

        rows = self._client.query_map(bt.storage.SubtensorModule.Uids, [netuid], block=block)
        return {str(hotkey): int(uid) for hotkey, uid in rows}

    def coldkeys(self, hotkeys: Sequence[str], block: int) -> dict[str, str]:
        import bittensor as bt

        if not hotkeys:
            return {}
        owners = self._client.query_batch(
            bt.storage.SubtensorModule.Owner, [[hk] for hk in hotkeys], block=block
        )
        return {hk: str(owner) for hk, owner in zip(hotkeys, owners, strict=True)}

    def owner_hotkey(self, netuid: int, block: int) -> str | None:
        import bittensor as bt

        value = self._client.query(bt.storage.SubtensorModule.SubnetOwnerHotkey, [netuid], block=block)
        return None if value is None else str(value)

    def registry_hash(self, netuid: int, block: int) -> str | None:
        owner = self.owner_hotkey(netuid, block)
        if owner is None:
            return None
        for raw in self.commitments(netuid, block):
            if raw.hotkey == owner:
                return sha256_field(raw.fields)
        return None

    def used_space(self, netuid: int, hotkey: str) -> int | None:
        import bittensor as bt

        value = self._client.query(bt.storage.Commitments.UsedSpaceOf, [netuid, hotkey])
        if not isinstance(value, dict):
            return None
        used: Any = value.get("used_space")
        return int(used) if isinstance(used, int) else None

    def max_space(self) -> int | None:
        import bittensor as bt

        value = self._client.query(bt.storage.Commitments.MaxSpace)
        return int(value) if isinstance(value, int) else None

    def commit_reveal_enabled(self, netuid: int) -> bool:
        return bool(self._client.subnets.commit_reveal_enabled(netuid))

    def last_update(self, netuid: int, hotkey: str) -> int | None:
        import bittensor as bt

        uid = self._client.query(bt.storage.SubtensorModule.Uids, [netuid, hotkey])
        if uid is None:
            return None
        # Keyed by the mechanism storage index, which is the netuid for mechanism 0.
        last: Any = self._client.query(bt.storage.SubtensorModule.LastUpdate, [netuid])
        if not isinstance(last, list | tuple) or int(uid) >= len(last):
            return None
        return int(last[int(uid)])

    def submit_commitment(self, netuid: int, info: Mapping[str, Any], wallet: Any) -> Submitted:
        import bittensor as bt

        call = bt.calls.Commitments.set_commitment(netuid=netuid, info=dict(info))
        result = self._client.submit_call(call, wallet, signer="hotkey")
        return Submitted(bool(result.success), str(result.message or result.error or ""))

    def set_weights(
        self, netuid: int, uids: Sequence[int], weights: Sequence[float], version_key: int, wallet: Any
    ) -> Submitted:
        import bittensor as bt

        intent = bt.SetWeights(
            netuid=netuid, uids=list(uids), weights=list(weights), version_key=version_key
        )
        result = self._client.execute(intent, wallet)
        return Submitted(bool(result.success), str(result.message or result.error or ""))
