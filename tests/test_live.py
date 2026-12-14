"""Live reads against public endpoints. Skipped by default; run with `pytest -m chain`.

Read only: nothing here signs or sends a transaction."""

from __future__ import annotations

import pytest

from forecast.chain import connect
from forecast.host import BittensorHost
from forecast.source import ChainSource, block_at_or_before

pytestmark = pytest.mark.chain


def test_archive_source_reads_a_day_old_block() -> None:
    view = ChainSource(connect("archive"))
    head = view.head()
    block = head - 7_200
    subnets = view.subnets(block)
    assert subnets is not None and 64 in subnets
    assert view.burn(64, block) == subnets[64].burn_rao
    state = view.neurons(64, block)
    assert state is not None and state.neurons and state.price_tao > 0
    assert block_at_or_before(view, view.timestamp(block)) == block


def test_testnet_host_reads_commitments_and_uids() -> None:
    host = BittensorHost(connect("test"))
    block = host.finalized()
    uids = host.uids(1, block)
    assert uids
    for raw in host.commitments(1, block):
        assert raw.block <= block
