"""ADR-081: rug sprint shadow study, wallet watch alerts and the recorder's watch reads."""

from __future__ import annotations

import json
from datetime import timedelta
from pathlib import Path

import pytest

from tests.unit.test_meme_recorder import (
    NOW,
    POOL,
    TOKEN,
    FakeFeeds,
    _dex_pair,
    _gecko_pool,
    _recorder,
    _trade,
)
from tests.unit.test_moonbot import _bot, _launch, _opened, _run, _snap, _trades
from trader.meme.sprint import VARIANTS, SprintStudy


def _unsafe_launch(pool: str = "P1", token: str = "T1") -> list[dict]:
    """A hot coin with no safety report: Moonbot skips it (no_safety_report)."""
    return [e for e in _launch(pool, token) if e["type"] != "SAFETY"]


def _rows(study: SprintStudy) -> dict[str, dict]:
    return {r["variant"]: r for r in study.summary()["variants"]}


def test_a_safety_skip_becomes_a_shadow_trade_that_banks_at_2x(tmp_path: Path) -> None:
    bot = _bot(tmp_path)
    rows = _run(bot, _unsafe_launch())
    assert rows[-1]["type"] == "SKIPPED" and rows[-1]["reason"] == "no_safety_report"
    _run(bot, [_snap("P1", "T1", 26, 1.0), _snap("P1", "T1", 27, 2.6), _snap("P1", "T1", 28, 3.5)])
    study = bot.sprint.summary()
    assert study["candidates"] == 1 and study["candidates_by_reason"] == {"no_safety_report": 1}
    by_name = _rows(bot.sprint)
    two = by_name["tp2x_stop35_max30m"]
    assert two["ends"] == {"take_profit": 1} and two["avg_return_pct"] > 90
    ladder = by_name["tp2x+3x_stop35_max30m"]
    assert ladder["ends"] == {"take_profit": 1}
    assert ladder["avg_return_pct"] > two["avg_return_pct"]  # half sold at 3.5x
    # Shadow only: Moonbot itself never bought and its money is untouched.
    assert bot.positions == {} and bot.cash == pytest.approx(10000.0)
    assert bot.summary()["sprint_study"]["variants"]


def test_a_rug_writes_shadow_trades_off_and_feeds_the_rug_profile(tmp_path: Path) -> None:
    bot = _bot(tmp_path)
    _run(bot, _unsafe_launch())
    _run(bot, [_snap("P1", "T1", 26, 1.0), _snap("P1", "T1", 30, 1.4)])
    _run(bot, [_snap("P1", "T1", 41, 1.1)])  # 15 minutes in: the 15-minute variants sell
    _run(bot, [_snap("P1", "T1", 42, 0.01, liq=500.0), _snap("P1", "T1", 43, 0.01, liq=500.0)])
    rows = _rows(bot.sprint)
    assert rows["tp2x_stop35_max60m"]["ends"] == {"rug": 1}
    assert rows["tp2x_stop35_max60m"]["avg_return_pct"] < -100  # all of it plus fees
    assert rows["tp1.5x_stop20_max15m"]["ends"] == {"time": 1}  # out before the rug
    profile = bot.sprint.summary()["rug_profile"]
    assert profile["rugs"] == 1 and profile["median_peak_x"] == pytest.approx(1.4)
    assert profile["median_min_to_rug"] == pytest.approx(42.0)
    assert profile["reached_2x_pct"] == 0.0


def test_a_busy_skip_is_not_a_candidate(tmp_path: Path) -> None:
    bot = _bot(tmp_path, max_open_positions=1)
    _opened_bot = _opened(tmp_path, max_open_positions=1)
    rows = _run(_opened_bot, _launch("P2", "T2", creator="C2"))
    assert rows[-1]["reason"] == "max_open_positions"
    _run(_opened_bot, [_snap("P2", "T2", 26, 1.0)])
    assert _opened_bot.sprint.summary()["candidates"] == 0
    assert bot.sprint.summary() == {
        "candidates": 0,
        "candidates_by_reason": {},
        "open": 0,
        "variants": [],
        "rug_profile": {"rugs": 0},
    }


def test_the_grid_is_a_fixed_measuring_stick() -> None:
    assert len(VARIANTS) == 24 and len({v.name for v in VARIANTS}) == 24
    assert all(v.stop_pct > 0 and v.max_min > 0 for v in VARIANTS)


def test_a_creator_sell_on_a_held_coin_raises_a_wallet_alert(tmp_path: Path) -> None:
    bot = _opened(tmp_path)
    rows = _run(bot, [_trades("P1", "T1", 40, [("C1", "sell", 250.0), ("Q", "sell", 10.0)])])
    alerts = [r for r in rows if r["type"] == "WALLET_ALERT"]
    assert len(alerts) == 1 and alerts[0]["sold_usd"] == 250.0
    assert alerts[0]["sellers"] == [{"wallet": "C1", "why": ["creator"], "usd": 250.0}]
    assert "P1" in bot.positions  # logging only: no exit on an alert


def test_ordinary_sellers_raise_no_alert(tmp_path: Path) -> None:
    bot = _opened(tmp_path)
    rows = _run(bot, [_trades("P1", "T1", 40, [("Q", "sell", 900.0), ("C1", "buy", 50.0)])])
    assert [r for r in rows if r["type"] == "WALLET_ALERT"] == []


def test_recorder_reads_trades_of_held_coins_on_the_watch_cadence(tmp_path: Path) -> None:
    feeds = FakeFeeds()
    feeds.pools = [_gecko_pool(POOL, TOKEN, NOW, "24998.78")]
    feeds.pairs = [_dex_pair(TOKEN, POOL, 24998.78)]
    rec = _recorder(tmp_path, feeds)
    rec.run_once(NOW)
    summary = tmp_path / "state" / "moonbot-500-summary.json"
    summary.write_text(json.dumps({"open": [{"pool": POOL}]}))
    (tmp_path / "state" / "moonbot-summary.json").write_text("{not json")  # mid-write

    feeds.trades = [_trade("w1", "W1", "sell")]
    first = rec.run_once(NOW + timedelta(minutes=2))
    watch = [e for e in first if e["type"] == "TRADES" and e["check"] == "watch"]
    assert len(watch) == 1 and watch[0]["trades"][0]["wallet"] == "W1"

    calls = len([u for u in feeds.urls if u.endswith("/trades")])
    rec.run_once(NOW + timedelta(minutes=3))  # under 180 s since the last watch read
    assert len([u for u in feeds.urls if u.endswith("/trades")]) == calls

    feeds.trades = [_trade("w1", "W1", "sell")]  # nothing new: no event, but it was read
    later = rec.run_once(NOW + timedelta(minutes=5, seconds=30))
    assert not [e for e in later if e.get("check") == "watch"]
    assert rec.state["counts"]["watch"] == 2


def test_an_unheld_coin_is_not_watched(tmp_path: Path) -> None:
    feeds = FakeFeeds()
    feeds.pools = [_gecko_pool(POOL, TOKEN, NOW, "24998.78")]
    feeds.pairs = [_dex_pair(TOKEN, POOL, 24998.78)]
    rec = _recorder(tmp_path, feeds)
    rec.run_once(NOW)
    (tmp_path / "state" / "moonbot-summary.json").write_text(json.dumps({"open": []}))
    rec.run_once(NOW + timedelta(minutes=2))
    assert not [u for u in feeds.urls if u.endswith("/trades")]


def test_a_bad_spike_sells_at_the_target_not_the_spike(tmp_path: Path) -> None:
    bot = _bot(tmp_path)
    _run(bot, _unsafe_launch())
    _run(bot, [_snap("P1", "T1", 26, 1.0), _snap("P1", "T1", 27, 50000.0)])
    two = _rows(bot.sprint)["tp2x_stop35_max30m"]
    assert two["ends"] == {"take_profit": 1}
    assert 90 < two["avg_return_pct"] < 100  # 2x less impact and fees, never 50,000x
    assert two["median_return_pct"] == two["avg_return_pct"]
