"""Trade chart data and the live stream (ADR-079)."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

from trader.ui.live import LiveFeed, StreamGate, stream_messages
from trader.ui.trade_view import candle_window, find_trade, ladder_levels, trade_payload

LADDER = [
    {"at_r": "2", "close_pct": "25"},
    {"at_r": "4", "close_pct": "25"},
    {"at_r": "6", "close_pct": "50"},
]
OPEN = "2026-12-15T04:00:00+00:00"


def _events() -> list[dict[str, Any]]:
    return [
        {"event": "ACCOUNT_STARTED", "at_utc": "2026-12-15T00:00:00+00:00", "cash_usd": "10000"},
        {
            "event": "OPENED",
            "at_utc": OPEN,
            "market": "SOL",
            "side": "short",
            "entry": "100",
            "stop_price": "110",
            "liquidation_price": "130",
            "size_usd": "1000",
        },
        {
            "event": "OPENED",
            "at_utc": "2026-12-15T05:00:00+00:00",
            "market": "BTC",
            "side": "long",
            "entry": "90000",
            "stop_price": "88000",
        },
        {
            "event": "AI_DECISION",
            "at_utc": "2026-12-15T08:00:00+00:00",
            "market": "SOL",
            "action": "tighten_stop",
            "applied": True,
            "refused": None,
            "stop_price": "104",
            "price": "95",
            "reason": "momentum fading",
        },
        {
            "event": "TAKE_PROFIT",
            "at_utc": "2026-12-15T09:00:00+00:00",
            "market": "SOL",
            "side": "short",
            "step": 1,
            "exit": "80",
            "pnl_usd": "50",
            "fees_usd": "1",
        },
        {
            "event": "TAKE_PROFIT",
            "at_utc": "2026-12-15T10:00:00+00:00",
            "market": "SOL",
            "side": "short",
            "step": 2,
            "exit": "60",
            "pnl_usd": "100",
            "fees_usd": "1",
        },
        {
            "event": "CLOSED",
            "at_utc": "2026-12-15T12:00:00+00:00",
            "market": "SOL",
            "side": "short",
            "exit": "70",
            "pnl_usd": "150",
            "fees_usd": "2",
            "reason": "STOP_LOSS",
        },
        {
            "event": "AI_DECISION_GRADED",
            "at_utc": "2026-12-15T14:00:00+00:00",
            "market": "SOL",
            "decided_utc": "2026-12-15T08:00:00+00:00",
            "verdict": "right",
            "move_after": "-3%",
        },
        {
            "event": "OPENED",
            "at_utc": "2026-12-16T04:00:00+00:00",
            "market": "SOL",
            "side": "long",
            "entry": "70",
            "stop_price": "65",
        },
    ]


def _rows(tf: str) -> list[list[float]]:
    start = int(datetime(2026, 12, 14, tzinfo=UTC).timestamp() * 1000)
    step = 3_600_000 if tf == "1h" else 14_400_000
    return [[start + i * step, 100.0, 101.0, 99.0, 100.0, 1.0] for i in range(200)]


def test_ladder_levels_short_uses_opening_stop_distance() -> None:
    lv = ladder_levels("short", Decimal("100"), Decimal("110"), LADDER)
    assert [x["price"] for x in lv] == ["80", "60", "40"]
    assert ladder_levels("long", None, None, LADDER) == []


def test_trade_payload_expected_case() -> None:
    now = datetime(2026, 12, 17, tzinfo=UTC)
    t = trade_payload(_events(), "SOL", OPEN, _rows, LADDER, stop_now="99", now=now)
    assert t is not None
    kinds = [m["kind"] for m in t["markers"]]
    assert kinds == [
        "open",
        "ai",
        "stop_moved",
        "take_profit",
        "stop_moved",
        "take_profit",
        "stop_moved",
        "close",
    ]
    ai = t["markers"][1]
    assert ai["verdict"] == "right" and ai["reason"] == "momentum fading"
    # TP1 moves the stop to about breakeven (the entry), TP2 to TP1.
    assert t["markers"][4]["price"] == "100" and t["markers"][6]["price"] == "80"
    assert t["markers"][-1]["net_usd"] == "148"
    assert t["closed_at"] == "2026-12-15T12:00:00+00:00" and t["stop_now"] is None
    assert t["timeframe"] == "1h" and t["candles"]
    lo = datetime(2026, 12, 14, 16, tzinfo=UTC).timestamp() * 1000
    assert all(c[0] >= lo for c in t["candles"])


def test_trade_stops_at_next_open_when_close_line_lost() -> None:
    ev = [e for e in _events() if e["event"] != "CLOSED"]
    found = find_trade(ev, "SOL", OPEN)
    assert found is not None and found["closed"] is None
    assert all(e["at_utc"] < "2026-12-16" for e in found["events"])


def test_unknown_trade_is_none() -> None:
    assert trade_payload(_events(), "SOL", "2026-01-01T00:00:00+00:00", _rows, LADDER) is None


def test_old_trade_uses_4h_candles() -> None:
    tf, lo, hi = candle_window(OPEN, None, datetime(2027, 2, 1, tzinfo=UTC))
    assert tf == "4h" and lo < hi


def _write(p: Path, *events: dict[str, Any]) -> None:
    with p.open("a", encoding="utf-8") as f:
        for e in events:
            f.write(json.dumps(e) + "\n")


def test_live_feed_sends_only_new_lines(tmp_path: Path) -> None:
    log = tmp_path / "perps-paper-events.jsonl"
    _write(log, {"event": "OPENED", "at_utc": "a", "market": "SOL"})
    feed = LiveFeed({"main": log, "degen": tmp_path / "missing.jsonl"})
    assert feed.poll() == []
    _write(
        log,
        {"event": "DAY_ROLLED", "at_utc": "b"},
        {"event": "CLOSED", "at_utc": "c", "market": "SOL", "pnl_usd": "5", "secret_x": 1},
    )
    with log.open("a") as f:
        f.write('{"event": "OPENED", "at_u')  # half-written line waits
    out = feed.poll()
    assert out == [
        {"account": "main", "at_utc": "c", "event": "CLOSED", "market": "SOL", "pnl_usd": "5"}
    ]
    with log.open("a") as f:
        f.write('tc": "d", "market": "BTC"}\n')
    assert [e["market"] for e in feed.poll()] == ["BTC"]


def test_live_feed_restarts_after_log_shrinks(tmp_path: Path) -> None:
    log = tmp_path / "e.jsonl"
    _write(log, *[{"event": "DAY_ROLLED", "at_utc": str(i)} for i in range(5)])
    feed = LiveFeed({"main": log})
    log.write_text(json.dumps({"event": "OPENED", "at_utc": "z", "market": "ETH"}) + "\n")
    assert [e["market"] for e in feed.poll()] == ["ETH"]


def test_stream_messages_hello_events_heartbeat(tmp_path: Path) -> None:
    log = tmp_path / "e.jsonl"
    log.write_text("")
    feed = LiveFeed({"main": log})
    t = [0.0]

    def sleep(s: float) -> None:
        t[0] += s
        if t[0] == 2.0:
            _write(log, {"event": "TAKE_PROFIT", "at_utc": "x", "market": "SOL", "step": 1})

    chunks = list(
        stream_messages(feed, seconds=30, poll=2, heartbeat=10, clock=lambda: t[0], sleep=sleep)
    )
    assert chunks[0].startswith(b"retry:") and b"event: hello" in chunks[0]
    assert b'"TAKE_PROFIT"' in chunks[1]
    assert b": keep-alive\n\n" in chunks


def test_stream_gate_caps_streams() -> None:
    g = StreamGate(2)
    assert g.enter() and g.enter() and not g.enter()
    g.leave()
    assert g.enter()


def test_a_bank_that_moved_the_stop_is_drawn_and_a_refused_one_is_not() -> None:
    """ADR-108: the chart shows the AI's stop only when it really moved."""
    for moved, want in ((True, 1), (False, 0), (None, 0)):
        bank = {"action": "take_profit", "stop_moved": moved}
        rows = [r | bank if r["event"] == "AI_DECISION" else r for r in _events()]
        out = trade_payload(
            rows, "SOL", OPEN, _rows, LADDER, now=datetime(2026, 12, 16, tzinfo=UTC)
        )
        assert out is not None
        ai = [m for m in out["markers"] if m["kind"] == "stop_moved" and m["by"] == "AI"]
        assert len(ai) == want
