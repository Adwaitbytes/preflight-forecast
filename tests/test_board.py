from __future__ import annotations

import json

import pytest

from forecast.board import build_board, reliability
from forecast.store import Store

from .test_validator import miners, play, validator
from .world import network


def test_reliability_bins_and_brier() -> None:
    table = reliability([(0.05, False), (0.08, True), (0.95, True), (1.0, True)])
    assert [b["count"] for b in table["bins"]] == [2, 2]
    assert table["bins"][0]["observed"] == 0.5 and table["bins"][1]["hi"] == 1.0
    assert table["brier"] == pytest.approx((0.05**2 + 0.92**2 + 0.05**2 + 0.0) / 4)
    assert reliability([]) == {"bins": [], "n": 0, "brier": None}


def test_board_shows_consensus_leaders_hashes_and_calibration() -> None:
    net = network()
    store = Store(":memory:")
    v = validator(net, store, dry_run=True)
    players = miners(net)
    play(net, v, range(1, 15), players)
    names = {m.config.hotkey: name for name, m in players.items()}
    board = build_board(store, source="test world", generated_at="now", labels=names)
    json.dumps(board, allow_nan=False)
    consensus = board["consensus"]
    assert consensus["round"] == 13 and consensus["rows"]  # round 14 opens a round later
    assert all(r["forecasts"] == 2 and 0.0 <= r["median"] <= 1.0 for r in consensus["rows"])
    medians = [r["median"] for r in consensus["rows"]]
    assert medians == sorted(medians, reverse=True)
    leaders = board["leaderboard"]["rows"]
    assert leaders[0]["name"] == "informed" and leaders[0]["eligible"]
    assert {m["name"] for m in leaders} == {"informed", "persistence"}
    assert [r["sha256"] for r in board["rounds"]] == [h for _, h, _ in store.round_scores()]
    assert board["reliability"]["miners"]["n"] > 0 and board["reliability"]["baseline"]["n"] > 0
    assert board["registry_sha256"] == net.loaded.hex
