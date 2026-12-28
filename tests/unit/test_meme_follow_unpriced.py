"""ADR-098: a held coin that lost its price is booked as a full loss."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError
from typer.testing import CliRunner

from trader.cli.main import app
from trader.meme.follow import FollowFilters, FollowLane, load_follow_params

from .test_meme_follow import FOLLOW, _buy, _price, _run, _t


def _lane(since: str | None = None) -> FollowLane:
    lane = FollowLane(load_follow_params(FOLLOW), unpriced_from=since)
    _run(lane, [_buy(0), _price(3, 1.0)])
    assert list(lane.positions) == ["M1"]
    return lane


def _others(start: float, minutes: float) -> list[dict[str, Any]]:
    """Another coin priced every 20 s: the feed works."""
    return [_price(start + 20 * i, 1.0, "OTHER") for i in range(int(minutes * 3) + 1)]


def test_a_coin_without_a_price_for_30_minutes_is_a_full_loss() -> None:
    lane = _lane()
    cost, cash = lane.positions["M1"].cost_usd, lane.cash
    assert _run(lane, _others(3, 29.5)) == []
    (row,) = _run(lane, _others(3 + 29.5 * 60, 1))
    assert (row["type"], row["reason"], row["price"]) == ("CLOSED", "unpriced", 0.0)
    assert row["pnl_usd"] == pytest.approx(-cost, abs=0.01) and row["pnl_pct"] == -100
    assert lane.positions == {} and lane.cash == cash == lane.equity()


def test_profit_already_banked_is_kept() -> None:
    lane = _lane()
    _run(lane, [_price(20, 2.5)])  # first take-profit
    pos = lane.positions["M1"]
    banked, cost = pos.realized_usd, pos.cost_usd
    assert banked > 0
    row = _run(lane, _others(20, 31))[-1]
    assert row["reason"] == "unpriced"
    assert row["pnl_usd"] == pytest.approx(banked - cost, abs=0.01)


def test_a_price_starts_the_count_again() -> None:
    lane = _lane()
    lane.positions["M1"].opened = _t(3600)  # keep the time limit out of this test
    _run(lane, [*_others(3, 25), _price(1510, 1.0), *_others(1520, 25)])
    assert list(lane.positions) == ["M1"]


def test_a_flat_price_is_not_a_missing_price() -> None:
    # Holders waiting out early sellers: no trades, the same quote every 20 s, for two hours.
    lane = _lane()
    lane.positions["M1"].opened = _t(86_400)  # keep the time limit out of this test
    both = [r for i in range(1, 361) for r in (_price(20 * i, 1.0, "OTHER"), _price(20 * i, 1.0))]
    assert _run(lane, both) == []
    assert list(lane.positions) == ["M1"]
    # The quotes stop while the feed goes on: now it is gone.
    assert _run(lane, _others(7200, 31))[-1]["reason"] == "unpriced"


def test_a_price_in_the_answer_that_reaches_the_limit_saves_the_coin() -> None:
    lane = _lane()
    lane.positions["M1"].opened = _t(3600)  # keep the time limit out of this test
    assert _run(lane, _others(3, 29.9)) == []
    last = 3 + 30 * 60
    assert _run(lane, [_price(last, 1.0, "OTHER"), _price(last, 1.0)]) == []
    assert list(lane.positions) == ["M1"]


def test_two_coins_due_together_both_close() -> None:
    lane = _lane()
    _run(lane, [_buy(4, "M2"), _price(7, 1.0, "M2")])
    rows = _run(lane, _others(7, 31))
    assert sorted(r["mint"] for r in rows if r["reason"] == "unpriced") == ["M1", "M2"]
    assert lane.positions == {}


def test_a_feed_outage_is_not_the_coins_fault() -> None:
    lane = _lane()
    rows = _run(lane, [_price(86_400, 1.0, "OTHER"), _price(86_420, 1.0, "OTHER")])
    assert rows == [] and list(lane.positions) == ["M1"]


def test_nothing_counts_before_the_rule_started() -> None:
    lane = _lane(since=_t(7200))
    assert _run(lane, _others(3, 119)) == []
    assert _run(lane, _others(7200, 29)) == []
    assert _run(lane, _others(7200 + 29 * 60, 2))[0]["reason"] == "unpriced"


def test_a_zero_limit_is_refused() -> None:
    raw = load_follow_params(FOLLOW).filters.model_dump()
    with pytest.raises(ValidationError):
        FollowFilters.model_validate(raw | {"unpriced_close_min": 0})


def test_a_restart_keeps_the_run_and_saves_the_rules_start_once(_isolated_data: Path) -> None:
    start = datetime.now(UTC) - timedelta(hours=3)

    def at(row: dict[str, Any], seconds: float) -> dict[str, Any]:
        return {**row, "ts": (start + timedelta(seconds=seconds)).isoformat()}

    first = {"run_start": at({}, -60)["ts"], "journaled_until": at({}, 3)["ts"], "version": 1}
    state = _isolated_data / "state" / "follow.json"
    state.parent.mkdir(parents=True)
    state.write_text(json.dumps(first | {"min_liquidity_from": first["run_start"]}))
    feed = _isolated_data / "meme" / "watch"
    feed.mkdir(parents=True)
    # Two hours without a price for M1, all before this code first ran.
    rows = [at(_buy(0), 0), at(_price(3, 1.0) | {"pair_created_ms": None}, 3)]
    rows += [at(_price(0, 1.0, "OTHER"), 20.0 * i) for i in range(1, 360)]
    for r in rows:
        with (feed / f"{r['ts'][:10]}.jsonl").open("a") as fh:
            fh.write(json.dumps(r) + "\n")

    starts = []
    cmd = ["meme", "follow", "run", "--config", str(FOLLOW), "--polls", "1", "--poll-s", "0"]
    for _ in range(2):
        r = CliRunner().invoke(app, cmd)
        assert r.exit_code == 0, r.output
        saved = json.loads(state.read_text())
        assert saved["run_start"] == first["run_start"]
        assert saved["min_liquidity_from"] == first["run_start"]
        starts.append(saved["unpriced_from"])
        summary = json.loads((state.parent / "follow-summary.json").read_text())
        assert [p["mint"] for p in summary["open"]] == ["M1"] and summary["closed_trades"] == 0
    assert starts[0] == starts[1]
