"""Ground truth read from the chain at a given block. Read only.

Every reader takes an explicit block and nothing else that changes over time, so the same
call on an archive node always returns the same answer. Validators resolving the same round
therefore agree on its outcome without talking to each other.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol

ENDPOINTS: dict[str, str] = {
    "finney": "wss://entrypoint-finney.opentensor.ai:443",
    "archive": "wss://archive.chain.opentensor.ai:443",
    "test": "wss://test.finney.opentensor.ai:443",
    "local": "ws://127.0.0.1:9944",
}
# A lite node keeps only recent state, so resolving a round from days ago needs an archive.
DEFAULT_ENDPOINT = ENDPOINTS["archive"]
U16_MAX = 65_535
# `Keys` is a ValueQuery: an empty seat decodes to the all-zero AccountId, not to None.
ZERO_ACCOUNT = "5C4hrfjw9DjXZTzV3MwzrrAr9P1MJhSrvWGWqi1eSuyUpnhM"


class StorageClient(Protocol):
    """The one method of `bittensor.Subtensor` the readers need, so tests can pass a fake."""

    def query(self, item: Any, params: list[Any] | None = None, *, block: int | None = None) -> Any: ...


class ChainReadError(RuntimeError):
    """The chain answered with something these readers do not understand."""


def resolve_endpoint(value: str | None) -> str:
    raw = (value or "archive").strip()
    if raw.lower() in ENDPOINTS:
        return ENDPOINTS[raw.lower()]
    if raw.startswith(("ws://", "wss://")):
        return raw
    raise ValueError(f"unknown network {raw!r}: use {', '.join(ENDPOINTS)} or a ws:// or wss:// URL")


def connect(endpoint: str | None = None) -> StorageClient:
    """A live client. Imported here because loading bittensor takes seconds, and nothing
    else in this package needs it."""
    import bittensor as bt

    return bt.Subtensor(resolve_endpoint(endpoint))


def _int(value: Any, what: str) -> int:
    rao = getattr(value, "rao", None)  # some SDK paths wrap balances in a Balance object
    if rao is not None:
        return int(rao)
    if isinstance(value, bool) or not isinstance(value, int):
        raise ChainReadError(f"{what}: expected an integer, got {value!r}")
    return value


def _check_block(block: int) -> None:
    if block < 0:
        raise ValueError(f"block {block} is negative")


@dataclass(frozen=True)
class ChainReader:
    client: StorageClient

    def _query(self, name: str, params: list[Any], block: int) -> Any:
        _check_block(block)
        return self.client.query(("SubtensorModule", name), params, block=block)

    def seats_at(self, netuid: int, block: int) -> int:
        return _int(self._query("SubnetworkN", [netuid], block), f"SubnetworkN[{netuid}]")

    def burn_at(self, netuid: int, block: int) -> int:
        """The registration burn in rao."""
        return _int(self._query("Burn", [netuid], block), f"Burn[{netuid}]")

    def _vector_entry(self, name: str, netuid: int, uid: int, block: int) -> int | None:
        vector = self._query(name, [netuid], block)
        if not isinstance(vector, list):
            raise ChainReadError(f"{name}[{netuid}]: expected a list, got {type(vector).__name__}")
        entries: list[Any] = vector
        if not 0 <= uid < len(entries):
            return None
        return _int(entries[uid], f"{name}[{netuid}][{uid}]")

    def incentive_at(self, netuid: int, uid: int, block: int) -> float | None:
        """The UID's share of miner emission in [0, 1], or None when the seat does not exist."""
        raw = self._vector_entry("Incentive", netuid, uid, block)
        return None if raw is None else raw / U16_MAX

    def emission_at(self, netuid: int, uid: int, block: int) -> int | None:
        """The UID's emission at its last epoch, in rao, or None when the seat does not exist."""
        return self._vector_entry("Emission", netuid, uid, block)

    def hotkey_at(self, netuid: int, uid: int, block: int) -> str | None:
        if not 0 <= uid < self.seats_at(netuid, block):
            return None
        hotkey = self._query("Keys", [netuid, uid], block)
        if not isinstance(hotkey, str):
            raise ChainReadError(f"Keys[{netuid}][{uid}]: expected an address, got {hotkey!r}")
        return None if hotkey == ZERO_ACCOUNT else hotkey

    def registered_at(self, netuid: int, uid: int, block: int) -> int:
        return _int(
            self._query("BlockAtRegistration", [netuid, uid], block),
            f"BlockAtRegistration[{netuid}][{uid}]",
        )

    def pruned_between(self, netuid: int, uid: int, start_block: int, end_block: int) -> bool:
        """Whether whoever held `uid` at `start_block` lost it by `end_block`.

        Two reads at each end rather than a scan: the seat changed hands if the hotkey
        differs, or if the registration block moved past `start_block`, which also catches a
        hotkey pruned and re-registered into the same UID in between.
        """
        if end_block <= start_block:
            raise ValueError(f"end_block {end_block} must be after start_block {start_block}")
        holder = self.hotkey_at(netuid, uid, start_block)
        if holder is None:
            raise ValueError(f"UID {uid} on subnet {netuid} was empty at block {start_block}")
        if self.hotkey_at(netuid, uid, end_block) != holder:
            return True
        return self.registered_at(netuid, uid, end_block) > start_block
