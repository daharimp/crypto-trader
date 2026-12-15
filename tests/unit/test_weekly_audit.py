"""Weekly strategy audit (ADR-073): store, feed, alternatives, after-exit checks, the rule."""

from __future__ import annotations

import dataclasses
import json
import math
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

from typer.testing import CliRunner

from tests.perps_support import fixture_params
from trader.cli.main import app
from trader.perps import weekly_audit as wa
from trader.perps.audit_replay import (
    AsOfFeed,
    load_store,
    merge_rows,
    refresh_store,
    replay,
    store_path,
    variants,
)
from trader.perps.audit_run import AuditAccount, render_markdown, run_audit, write_report

END = datetime(2026, 12, 14, tzinfo=UTC)
H = 3_600_000


def _hourly(days: int, start_px: float = 100.0, drift: float = -0.001) -> list[list[float]]:
    """A smooth falling (or rising) hourly series ending at END, with a small wave."""
    out, p = [], start_px
    t0 = int((END - timedelta(days=days)).timestamp() * 1000)
    for i in range(days * 24):
        o = p
        p = p * (1 + drift + 0.004 * math.sin(i / 9))
        out.append([t0 + i * H, o, max(o, p) * 1.001, min(o, p) * 0.999, p, 1.0])
    return out


def _agg(rows: list[list[float]], n: int) -> list[list[float]]:
    out = []
    for k in range(0, len(rows) - n + 1, n):
        g = rows[k : k + n]
        out.append([g[0][0], g[0][1], max(x[2] for x in g), min(x[3] for x in g), g[-1][4], 1.0])
    return out


def _store(root: Path, coins: list[str], days: int = 60) -> None:
    for i, c in enumerate(coins):
        h = _hourly(days, 100.0 + 10 * i)
        for tf, rows in (("1h", h), ("4h", _agg(h, 4)), ("1d", _agg(h, 24))):
            p = store_path(root, c, tf)
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(json.dumps(rows), encoding="utf-8")


# --- store and feed --------------------------------------------------------------------------
def test_merge_rows_replaces_same_time_and_sorts() -> None:
    merged = merge_rows([[2, 1, 1, 1, 1], [1, 0, 0, 0, 0]], [[2, 9, 9, 9, 9], [3, 3, 3, 3, 3]])
    assert [r[0] for r in merged] == [1, 2, 3]
    assert merged[1][1] == 9


def test_refresh_store_drops_the_forming_row_and_grows(tmp_path: Path) -> None:
    calls: list[tuple[str, str]] = []

    def fetch(symbol: str, tf: str) -> list[list[float]]:
        calls.append((symbol, tf))
        return [[1, 1, 1, 1, 1, 0], [2, 2, 2, 2, 2, 0], [3, 3, 3, 3, 3, 0]]

    refresh_store(tmp_path, ["BTC"], fetch)
    rows = json.loads(store_path(tmp_path, "BTC", "1h").read_text())
    assert [r[0] for r in rows] == [1, 2]  # the forming candle is never stored
    assert ("BTC/USD", "1d") in calls


def test_feed_answers_as_of_now_with_a_forming_candle(tmp_path: Path) -> None:
    _store(tmp_path, ["SOL"], days=40)
    feed = AsOfFeed(load_store(tmp_path, ["SOL"]))
    feed.now = END - timedelta(days=10, minutes=-4)
    rows = feed("SOL/USD", "1h")
    now_ms = feed.now.timestamp() * 1000
    assert len(rows) <= 720
    assert all(r[0] + H <= now_ms for r in rows[:-1])  # only completed candles before
    hour = now_ms - now_ms % H
    assert rows[-1][0] == hour and rows[-1][1] == rows[-1][4]  # forming at the hour's open


def test_feed_returns_nothing_before_the_data_begins(tmp_path: Path) -> None:
    _store(tmp_path, ["SOL"], days=5)
    feed = AsOfFeed(load_store(tmp_path, ["SOL"]))
    feed.now = END - timedelta(days=30)
    assert feed("SOL/USD", "4h") == []


# --- alternatives ----------------------------------------------------------------------------
def test_variants_change_one_thing_each() -> None:
    base = fixture_params(
        stop_loss_pct_of_collateral="40",
        take_profit_1_r="2",
        take_profit_1_close_pct="25",
        take_profit_2_r="4",
        take_profit_2_close_pct="25",
        take_profit_3_r="6",
    )
    three = dataclasses.replace(base, markets={**base.markets, "BTC": ""})
    vs = {v.name: v for v in variants(three)}
    assert list(vs)[0] == "current" and vs["current"].params is three
    assert vs["stop_tighter"].params.stop_loss_pct_of_collateral == Decimal(30)
    assert vs["stop_wider"].params.stop_loss_pct_of_collateral == Decimal(50)
    assert vs["no_ladder"].params.take_profits is None
    assert set(vs["drop_BTC"].params.markets) == {"SOL", "ETH"}
    assert {"drop_SOL", "drop_ETH"} <= set(vs)


def test_two_coins_and_no_ladder_mean_no_coin_or_ladder_alternatives() -> None:
    names = [v.name for v in variants(fixture_params())]
    assert names == ["current", "stop_tighter", "stop_wider"]


# --- after the exit ---------------------------------------------------------------------------
def _trade(reason: str, side: str = "short", entry: float = 100.0, exit_: float = 104.0) -> dict:
    return {
        "market": "SOL",
        "side": side,
        "entry": entry,
        "exit": exit_,
        "stop_at_entry": 104.0 if side == "short" else 96.0,
        "closed_at_utc": END.isoformat(),
        "exit_reason": reason,
    }


def _after(prices: list[float]) -> list[list[float]]:
    t0 = int(END.timestamp() * 1000)
    return [[t0 + i * H, p, p, p, p, 1.0] for i, p in enumerate(prices)]


def test_a_stop_followed_by_a_return_to_entry_is_flagged() -> None:
    c = wa.after_exit(_trade("STOP_LOSS"), _after([103, 101, 99.5] + [99.0] * 21))
    assert c["verdict"] == "stopped_then_recovered"
    held = wa.after_exit(_trade("STOP_LOSS"), _after([105.0] * 24))
    assert held["verdict"] == "stop_held"


def test_signal_exits_are_judged_by_which_r_came_first() -> None:
    t = _trade("SIGNAL_CHANGED", exit_=98.0)  # short closed at 98, 1R = 4
    assert wa.after_exit(t, _after([97, 95, 93.5] + [93.0] * 21))["verdict"] == "left_on_table"
    assert wa.after_exit(t, _after([99, 101, 102.5] + [103.0] * 21))["verdict"] == "good_exit"
    assert wa.after_exit(t, _after([98.5] * 24))["verdict"] == "neutral"


def test_too_soon_after_the_exit_is_not_judged() -> None:
    c = wa.after_exit(_trade("STOP_LOSS"), _after([100.0] * 5))
    assert c["verdict"] == "not_yet"


# --- the rule --------------------------------------------------------------------------------
def _row(name: str, ret: str, week: str, dd: str, n: int, h1: str = "0", h2: str = "0") -> dict:
    return {
        "name": name,
        "change": name,
        "return_pct": Decimal(ret),
        "week_return_pct": Decimal(week),
        "max_drawdown_pct": Decimal(dd),
        "closed_trades": n,
        "first_half_return_pct": Decimal(h1),
        "second_half_return_pct": Decimal(h2),
    }


def test_pick_proposes_the_best_alternative_that_passes_every_test() -> None:
    rows = [
        _row("current", "1", "0", "10", 20),
        _row("a", "4", "0", "11", 20, "1", "1"),
        _row("b", "6", "1", "12", 20, "2", "2"),
    ]
    best, why = wa.pick(rows)
    assert best is not None and best["name"] == "b"
    assert "b:" in why


def test_pick_keeps_the_settings_when_a_test_fails() -> None:
    cases = [
        _row("few_trades", "9", "1", "10", 9),
        _row("worse_week", "9", "-1", "10", 20),
        _row("deeper_dd", "9", "1", "12.5", 20),
        _row("small_gain", "2.9", "1", "10", 20),
        _row("bad_half", "9", "1", "10", 20, "-1", "5"),
    ]
    best, why = wa.pick([_row("current", "1", "0", "10", 20), *cases])
    assert best is None and "keep the current settings" in why
    assert not any(r["passes_rule"] for r in cases)


# --- actual week and Moonbot -----------------------------------------------------------------
def _events() -> list[dict[str, Any]]:
    t = END - timedelta(days=2)

    def at(h: int) -> str:
        return (t + timedelta(hours=h)).isoformat()

    return [
        {"event": "ACCOUNT_STARTED", "at_utc": at(0)},
        {"event": "OPENED", "at_utc": at(1), "market": "SOL", "side": "short", "entry": "100",
         "collateral_usd": "100", "fee_usd": "1", "stop_price": "104"},
        {"event": "CLOSED", "at_utc": at(5), "market": "SOL", "side": "short", "exit": "96",
         "pnl_usd": "40", "fees_usd": "1", "reason": "SIGNAL_CHANGED"},
        {"event": "OPENED", "at_utc": at(6), "market": "ETH", "side": "short", "entry": "50",
         "collateral_usd": "100", "fee_usd": "1", "stop_price": "52"},
        {"event": "CLOSED", "at_utc": at(9), "market": "ETH", "side": "short", "exit": "52",
         "pnl_usd": "-30", "fees_usd": "1", "reason": "STOP_LOSS"},
    ]  # fmt: skip


def test_actual_week_counts_trades_and_return() -> None:
    eq = [
        {"at_utc": (END - timedelta(days=2)).isoformat(), "equity_usd": "1000"},
        {"at_utc": (END - timedelta(hours=1)).isoformat(), "equity_usd": "1050"},
    ]
    a = wa.actual_week("main", _events(), eq, END - timedelta(days=7), END)
    assert a["closed_trades"] == 2 and a["wins"] == 1
    assert a["return_pct"] == "5.00"
    assert a["exit_reasons"] == {"SIGNAL_CHANGED": 1, "STOP_LOSS": 1}
    assert wa.run_start(_events()) == END - timedelta(days=2)


def test_moonbot_week_reads_its_own_journal() -> None:
    ts = (END - timedelta(days=1)).isoformat()
    old = (END - timedelta(days=9)).isoformat()
    ev = [
        {"type": "CLOSED", "ts": ts, "pnl_usd": 50, "reason": "tp"},
        {"type": "CLOSED", "ts": ts, "pnl_usd": -100, "reason": "rug"},
        {"type": "CLOSED", "ts": old, "pnl_usd": 999, "reason": "tp"},
        {"type": "SKIPPED", "ts": ts, "reason": "scam_tie"},
    ]
    m = wa.moonbot_week(ev, END - timedelta(days=7), END)
    assert m["closed_trades"] == 2 and m["rugs"] == 1 and m["net_pnl_usd"] == -50
    assert m["skipped"] == {"scam_tie": 1}


# --- end to end ------------------------------------------------------------------------------
def test_replay_runs_the_real_session_and_trades_the_trend(tmp_path: Path) -> None:
    _store(tmp_path, ["SOL", "ETH"], days=60)
    feed = AsOfFeed(load_store(tmp_path, ["SOL", "ETH"]))
    res = replay(
        "current", fixture_params(), feed, END - timedelta(days=5), END,
        timeframe="4h", signal_name="sma_stance_20_50",
    )  # fmt: skip
    opened = [e for e in res.events if e["event"] == "OPENED"]
    assert opened and all(e["side"] == "short" for e in opened)
    assert res.end_equity_usd > res.start_equity_usd  # short in a falling market
    assert res.equity and res.equity_at(END) == res.equity[-1][1]


def test_run_audit_writes_a_report_and_changes_no_setting(tmp_path: Path) -> None:
    _store(tmp_path, ["SOL", "ETH"], days=60)
    acct = AuditAccount("main", fixture_params(), "4h", "sma_stance_20_50", _events(), [])
    rep = run_audit(tmp_path, [acct], END, long_days=10, short_days=3)
    a = rep["accounts"][0]
    assert [v["name"] for v in a["alternatives"]] == ["current", "stop_tighter", "stop_wider"]
    assert a["long_window"]["days"] == 10.0
    assert a["after_exit"]["summary"]
    j, m = write_report(tmp_path, rep)
    assert json.loads(j.read_text())["accounts"][0]["account"] == "main"
    text = render_markdown(rep)
    assert "## main" in text and "**Proposal:**" in text and "## Moonbot" in text
    assert m.read_text() == text


def test_too_little_history_is_reported_not_replayed(tmp_path: Path) -> None:
    _store(tmp_path, ["SOL", "ETH"], days=3)
    acct = AuditAccount("main", fixture_params(), "4h", "sma_stance_20_50", [], [])
    a = run_audit(tmp_path, [acct], END)["accounts"][0]
    assert a["error"] == "not enough stored candles to replay"


def test_cli_refuses_an_unknown_account() -> None:
    res = CliRunner().invoke(app, ["audit", "weekly", "--no-fetch", "--account", "nope"])
    assert res.exit_code == 2
