"""ADR-111: a repeated price jump must fit the pool's size before the follow lane trades it."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from tests.unit.test_meme_follow import FOLLOW, _buy, _price, _run, _sell, _t
from tests.unit.test_meme_follow_min_pool import CMD
from trader.cli.main import app
from trader.meme.follow import FollowLane, load_follow_params
from trader.meme.follow_hold import HoldStudy
from trader.meme.follow_jump import JumpCheck

# The two fake wins: price at the buy, last good price, the repeated quote, pool before, and the
# pool worked back from what the sale booked (it cannot fetch more than half the pool).
FAKES = {
    "D8Mhy3sn (Dec 18, +$1,215)": (1.428e-05, 1.521e-05, 276.15, 25_156.85, 2_770.0),
    "9EhZgQNJ (Dec 31, +$4,955)": (1.325e-05, 1.987e-05, 904.34, 23_372.54, 10_180.0),
}


def _lane(since: str | None = _t(0)) -> FollowLane:
    return FollowLane(load_follow_params(FOLLOW), jump_pool_from=since)


def _types(rows: list[dict[str, Any]]) -> list[str]:
    return [r["type"] for r in rows]


@pytest.mark.parametrize("case", FAKES.values(), ids=list(FAKES))
@pytest.mark.parametrize("since", [None, _t(0)], ids=["before", "after"])
def test_the_two_fake_wins_are_refused(case: tuple[float, ...], since: str | None) -> None:
    bought, last, fake, pool, fake_pool = case
    lane = _lane(since)
    _run(lane, [_buy(0), _price(3, bought, liq=pool), _price(20, last, liq=pool)])
    assert _types(_run(lane, [_price(40, fake, liq=fake_pool)])) == ["PRICE_HELD"]
    rows = _run(lane, [_price(60, fake, liq=fake_pool)])
    if since is None:  # the bug: the whole ladder sells at the fake price
        assert _types(rows) == ["TAKE_PROFIT"] * 3 + ["CLOSED"] and rows[-1]["pnl_usd"] > 500
        return
    assert _types(rows) == ["PRICE_HELD"] and rows[0]["reason"] == "pool_too_small"
    assert rows[0]["liquidity_usd"] == fake_pool and rows[0]["last_liquidity_usd"] == pool
    assert lane.positions["M1"].step == 0 and lane.coins["M1"].price == last
    # More repeats add no rows, and a normal price takes over again.
    assert _run(lane, [_price(80, fake, liq=fake_pool), _price(100, fake, liq=fake_pool)]) == []
    assert _run(lane, [_price(120, last, liq=pool)]) == []
    assert lane.coins["M1"].held_price is None and not lane.coins["M1"].jump_refused


def test_a_jump_the_pool_can_explain_is_traded() -> None:
    lane = _lane()
    _run(lane, [_buy(0), _price(3, 1.0, liq=100_000.0)])
    # 36x the price needs about 6x the pool.
    assert _types(_run(lane, [_price(20, 36.0, liq=600_000.0)])) == ["PRICE_HELD"]
    rows = _run(lane, [_price(40, 36.0, liq=600_000.0)])
    assert _types(rows) == ["TAKE_PROFIT"] * 3 + ["CLOSED"] and rows[-1]["pnl_usd"] > 0


@pytest.mark.parametrize("other", [904.34, 6681.0], ids=["steady", "swinging"])
def test_a_coin_with_only_refused_quotes_ends_as_a_full_loss(other: float) -> None:
    # The pool that priced the coin is gone, so neither the time limit nor a wallet sale may
    # book the last good price: 30 minutes without a usable price is a full loss (ADR-098).
    lane = FollowLane(load_follow_params(FOLLOW), jump_pool_from=_t(0), adaptive_hold_from=_t(0))
    study = HoldStudy(lane, price_for_min=60)
    bought, last, fake, pool, fake_pool = FAKES["9EhZgQNJ (Dec 31, +$4,955)"]
    rows = []
    quotes = [_price(s, other if s % 40 else fake, liq=fake_pool) for s in range(40, 2400, 20)]
    for e in [_buy(0), _price(3, bought, liq=pool), _price(20, last, liq=pool), *quotes]:
        done = lane.step(e)
        study.on_event(e, done)
        rows += done
        if e is quotes[3]:
            rows += lane.step(_sell(101))
    assert _types(rows) == ["OPENED", "PRICE_HELD", "PRICE_HELD", "CLOSED"]
    assert rows[-1]["reason"] == "unpriced" and rows[-1]["pnl_pct"] == -100.0
    waited = datetime.fromisoformat(rows[-1]["ts"]) - datetime.fromisoformat(_t(40))
    assert timedelta(minutes=30) <= waited <= timedelta(minutes=31)


def test_exits_work_again_once_a_normal_price_returns() -> None:
    lane = _lane()
    _run(lane, [_buy(0), _price(3, 1.0), _price(20, 900.0), _price(40, 900.0), _sell(45)])
    assert _run(lane, [_price(60, 900.0)]) == []
    rows = _run(lane, [_price(80, 1.1)])
    assert rows[-1]["reason"] == "wallet_sold" and rows[-1]["price"] == pytest.approx(1.1)


def test_a_collapsed_pool_is_still_a_rug_on_the_repeat() -> None:
    lane = _lane()
    _run(lane, [_buy(0), _price(3, 1.0, liq=40_000.0), _price(20, 900.0, liq=5_000.0)])
    rows = _run(lane, [_price(40, 900.0, liq=100.0)])
    assert rows[-1]["reason"] == "rug" and rows[-1]["pnl_usd"] < 0


def test_a_refused_price_is_not_bought() -> None:
    lane = _lane()
    _run(lane, [_price(0, 1e-05, liq=20_000.0), _price(20, 400.0, liq=20_000.0), _buy(30)])
    assert _types(_run(lane, [_price(40, 400.0, liq=20_000.0)])) == ["PRICE_HELD"]
    assert lane.positions == {}


def test_the_check_needs_a_start_and_a_known_pool() -> None:
    args = (1.0, 10_000.0, 20_000.0, 20_000.0)
    assert not JumpCheck(None).refuses(_t(0), *args)
    assert not JumpCheck(_t(10)).refuses(_t(9), *args)
    assert JumpCheck(_t(10)).refuses(_t(10), *args)
    assert not JumpCheck(_t(10)).refuses(_t(10), 1.0, 10_000.0, 0.0, 20_000.0)


def test_a_restart_keeps_the_past_fake_and_saves_the_start_once(_isolated_data: Path) -> None:
    start = datetime.now(UTC) - timedelta(hours=1)
    shift = start - datetime.fromisoformat(_t(0))
    state = _isolated_data / "state" / "follow.json"
    state.parent.mkdir(parents=True)
    state.write_text(
        json.dumps({"run_start": start.isoformat(), "journaled_until": "", "version": 1})
    )
    feed = _isolated_data / "meme" / "watch"
    feed.mkdir(parents=True)
    fake = [_price(s, 904.34, liq=10_180.0) for s in (40, 60)]
    for e in [_buy(0), _price(3, 1.325e-05, liq=23_372.54), *fake]:
        ts = (datetime.fromisoformat(e["ts"]) + shift).isoformat()
        with (feed / f"{ts[:10]}.jsonl").open("a") as fh:
            fh.write(json.dumps({**e, "ts": ts, "pair_created_ms": None}) + "\n")
    starts = []
    for _ in range(2):
        out = CliRunner().invoke(app, CMD)
        assert out.exit_code == 0, out.output
        starts.append(json.loads(state.read_text())["jump_pool_from"])
    assert starts[0] == starts[1] > start.isoformat()
    log = (_isolated_data / "logs" / "follow-events.jsonl").read_text().splitlines()
    assert json.loads(log[-1])["reason"] == "ladder_done"  # the past replays as it happened
