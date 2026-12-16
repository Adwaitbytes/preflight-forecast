"""A `SourceView` built from plain functions, for exact, hand-checkable target tests."""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field

from forecast.source import NeuronState, SourceView, SubnetNeurons, SubnetState


@dataclass
class FnSource:
    burn_fn: Callable[[int, int], int | None] = lambda netuid, block: None
    subnets_fn: Callable[[int], Mapping[int, SubnetState] | None] = lambda block: None
    neurons_fn: Callable[[int, int], SubnetNeurons | None] = lambda netuid, block: None
    head_block: int = 10**9
    reads: list[tuple[str, int, int]] = field(default_factory=list[tuple[str, int, int]])

    def head(self) -> int:
        return self.head_block

    def timestamp(self, block: int) -> float:
        return 12.0 * block

    def block_at_or_after(self, timestamp: float) -> int:
        return math.ceil(timestamp / 12.0)

    def subnets(self, block: int) -> Mapping[int, SubnetState] | None:
        self.reads.append(("subnets", -1, block))
        return self.subnets_fn(block)

    def burn(self, netuid: int, block: int) -> int | None:
        self.reads.append(("burn", netuid, block))
        return self.burn_fn(netuid, block)

    def neurons(self, netuid: int, block: int) -> SubnetNeurons | None:
        self.reads.append(("neurons", netuid, block))
        return self.neurons_fn(netuid, block)


def subnet(netuid: int, tao: int, burn: int = 10**9, full: bool = True) -> SubnetState:
    return SubnetState(
        netuid=netuid,
        burn_rao=burn,
        tao_in_rao=tao,
        tempo=360,
        immunity_period=100,
        num_uids=4 if full else 3,
        max_uids=4,
    )


def neuron(
    uid: int,
    hotkey: str,
    emission: float,
    registered: int = 0,
    permit: bool = False,
    owner: bool = False,
    incentive: float = 0.0,
    last_update: int = 0,
) -> NeuronState:
    return NeuronState(
        uid=uid,
        hotkey=hotkey,
        coldkey=f"ck-{hotkey}",
        emission_rao=emission,
        validator_permit=permit,
        block_at_registration=registered,
        incentive=incentive,
        last_update=last_update,
        is_owner=owner,
    )


def neurons(netuid: int, block: int, rows: list[NeuronState], price: float = 0.01) -> SubnetNeurons:
    return SubnetNeurons(
        netuid=netuid, block=block, tempo=359, immunity_period=100, price_tao=price, neurons=tuple(rows)
    )


LITE_STATE = 256


class LiteNode:
    """A lite node over a world: state for the last 256 blocks only. Any older read is a
    test failure, which proves the validator never needs an archive."""

    def __init__(self, inner: SourceView, keep: int = LITE_STATE) -> None:
        self.inner = inner
        self.keep = keep

    def _check(self, block: int) -> None:
        head = self.inner.head()
        if block > head or head - block > self.keep:
            raise AssertionError(f"lite node asked for block {block} at head {head}")

    def head(self) -> int:
        return self.inner.head()

    def timestamp(self, block: int) -> float:
        self._check(block)
        return self.inner.timestamp(block)

    def block_at_or_after(self, timestamp: float) -> int:
        raise AssertionError("a lite node has no time index; SnapshotSource searches its window")

    def subnets(self, block: int) -> Mapping[int, SubnetState] | None:
        self._check(block)
        return self.inner.subnets(block)

    def burn(self, netuid: int, block: int) -> int | None:
        self._check(block)
        return self.inner.burn(netuid, block)

    def neurons(self, netuid: int, block: int) -> SubnetNeurons | None:
        self._check(block)
        return self.inner.neurons(netuid, block)


class PruningNode(LiteNode):
    """A lite node that refuses older reads the way a real one does, with an error the
    reader must take as missing state rather than a test failure."""

    def _check(self, block: int) -> None:
        head = self.inner.head()
        if block > head or head - block > self.keep:
            raise RuntimeError(f"State already discarded for block {block}")
