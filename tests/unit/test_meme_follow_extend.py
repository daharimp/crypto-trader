"""ADR-100: the follow lane holds a coin past 30 minutes while its price and pool keep up."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import yaml
from typer.testing import CliRunner

from trader.cli.main import app
from trader.meme.follow import FollowConfigUnresolvedError, FollowLane, load_follow_params
from trader.meme.follow_hold import HoldStudy

from .test_meme_follow import FOLLOW, _buy, _price, _run, _sell, _t

LIQ = 1_000_000.0
CMD = ["meme", "follow", "run", "--config", str(FOLLOW), "--polls", "1", "--poll-s", "0"]


def _held(since: str | None = _t(0)) -> FollowLane:
    """A lane holding M1, bought at 3 s and at 1.5x when it passes the 30-minute limit."""
    lane = FollowLane(load_follow_params(FOLLOW), adaptive_hold_from=since)
    _run(lane, [_buy(0), _price(3, 1.0), _price(1000, 1.5)])
    return lane


def _reasons(rows: list[dict[str, Any]]) -> list[str]:
    return [r.get("reason", r["type"]) for r in rows]


def test_a_coin_that_keeps_up_is_held_to_45_minutes() -> None:
    lane = _held()
    rows = _run(lane, [_price(1803, 1.5), _price(2400, 1.8), _price(2700, 1.7)])
    assert _reasons(rows) == ["HOLD_EXTENDED"] and rows[0]["price"] == 1.5
    rows = _run(lane, [_price(2703, 1.7)])
    assert _reasons(rows) == ["time_stop"] and rows[0]["pnl_pct"] > 60


def test_a_fall_from_the_high_since_the_limit_sells() -> None:
    lane = _held()
    # Down 8% from 1.8 is kept, down 10% is sold, although it is above the price at the limit.
    rows = _run(lane, [_price(1803, 1.5), _price(1900, 1.8), _price(1920, 1.656)])
    assert _reasons(rows) == ["HOLD_EXTENDED"]
    assert _reasons(_run(lane, [_price(1940, 1.62)])) == ["hold_price"]


def test_a_high_before_the_limit_does_not_count() -> None:
    lane = _held()
    rows = _run(lane, [_price(1500, 1.95), _price(1803, 1.5), _price(1823, 1.5)])
    assert _reasons(rows) == ["HOLD_EXTENDED"] and "M1" in lane.positions


def test_a_shrinking_pool_sells() -> None:
    lane = _held()
    rows = _run(lane, [_price(1803, 1.5), _price(1823, 1.5, liq=LIQ * 0.81)])
    assert _reasons(rows) == ["HOLD_EXTENDED"]
    assert _reasons(_run(lane, [_price(1843, 1.5, liq=LIQ * 0.8)])) == ["hold_pool"]


@pytest.mark.parametrize(
    ("events", "reason"),
    [
        ([_sell(1810), _price(1823, 1.5)], "wallet_sold"),
        ([_price(1823, 1.5, liq=500.0)], "rug"),
        ([_price(1823, 0.6)], "stop"),
    ],
)
def test_the_other_exits_come_first(events: list[dict[str, Any]], reason: str) -> None:
    lane = _held()
    _run(lane, [_price(1803, 1.5)])
    assert _reasons(_run(lane, events))[-1] == reason


def test_a_take_profit_still_sells_a_third() -> None:
    lane = _held()
    rows = _run(lane, [_price(1803, 1.5), _price(1823, 2.2)])
    assert _reasons(rows) == ["HOLD_EXTENDED", "TAKE_PROFIT"]
    assert lane.positions["M1"].step == 1


def test_a_first_price_after_45_minutes_sells_at_once() -> None:
    assert _reasons(_run(_held(), [_price(3000, 1.5)])) == ["time_stop"]


@pytest.mark.parametrize("since", [None, _t(1804)])
def test_a_limit_reached_before_the_rule_starts_sells_at_30_minutes(since: str | None) -> None:
    assert _reasons(_run(_held(since), [_price(1803, 1.5)])) == ["time_stop"]


def test_an_unapproved_hold_value_stops_the_lane(tmp_path: Path) -> None:
    raw = yaml.safe_load(FOLLOW.read_text())
    raw["risk"]["hold_max_min"]["status"] = "TBD"
    bad = tmp_path / "follow.yaml"
    bad.write_text(yaml.safe_dump(raw))
    with pytest.raises(FollowConfigUnresolvedError, match="hold_max_min"):
        load_follow_params(bad)
    raw["risk"]["hold_max_min"] |= {"status": "approved", "value": 20}
    bad.write_text(yaml.safe_dump(raw))
    with pytest.raises(ValueError, match="hold_max_min"):
        load_follow_params(bad)


def test_the_hold_study_grades_a_sale_made_by_the_checks() -> None:
    lane = FollowLane(load_follow_params(FOLLOW), adaptive_hold_from=_t(0))
    study = HoldStudy(lane, price_for_min=60)
    for e in [_buy(0), _price(3, 1.0), _price(1803, 1.5), _price(1823, 1.3)]:
        study.on_event(e, lane.step(e))
    assert study.live["M1"].row["reason"] == "hold_price"
    for s in range(1843, 9200, 20):
        study.on_event(e := _price(s, 1.3), lane.step(e))
    assert study.rows[0]["limit_x"] == pytest.approx(1.5 / 1.01, abs=0.01)
    assert list(study.summary()["groups"]) == ["extended/hold_price/unclear"]


def test_a_restart_keeps_past_sales_and_saves_the_start_once(_isolated_data: Path) -> None:
    start = datetime.now(UTC) - timedelta(hours=2)
    shift = start - datetime.fromisoformat(_t(0))
    state = _isolated_data / "state" / "follow.json"
    state.parent.mkdir(parents=True)
    run = {"run_start": start.isoformat(), "journaled_until": "", "version": 1}
    old = {"min_liquidity_from": start.isoformat(), "unpriced_from": start.isoformat()}
    state.write_text(json.dumps(run | old))
    feed = _isolated_data / "meme" / "watch"
    feed.mkdir(parents=True)
    for e in [_buy(0), _price(3, 1.0), _price(1803, 1.5), _price(1823, 1.9)]:
        ts = (datetime.fromisoformat(e["ts"]) + shift).isoformat()
        with (feed / f"{ts[:10]}.jsonl").open("a") as fh:
            fh.write(json.dumps({**e, "ts": ts, "pair_created_ms": None}) + "\n")
    starts = []
    for _ in range(2):
        out = CliRunner().invoke(app, CMD)
        assert out.exit_code == 0, out.output
        starts.append(json.loads(state.read_text())["adaptive_hold_from"])
    assert starts[0] == starts[1] > start.isoformat()
    log = (_isolated_data / "logs" / "follow-events.jsonl").read_text().splitlines()
    assert [json.loads(r).get("reason") for r in log] == [None, "time_stop"]
