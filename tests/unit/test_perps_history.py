"""History of the paper perps session rebuilt from its event log (read-only)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from trader.perps.history import read_history, with_history

OPEN_BTC = {
    "at_utc": "2026-01-01T04:00:00+00:00",
    "event": "OPENED",
    "market": "BTC",
    "side": "long",
    "size_usd": "4000",
    "collateral_usd": "800",
    "entry": "90000",
    "leverage": "5",
    "liquidation_price": "73000.00",
    "fee_usd": "2.40",
}
EVENTS: list[dict[str, Any]] = [
    {"at_utc": "2026-01-01T00:00:00+00:00", "event": "ACCOUNT_STARTED", "cash_usd": "10000"},
    OPEN_BTC,
    {
        "at_utc": "2026-01-01T08:00:00+00:00",
        "event": "OPENED",
        "market": "SUI",
        "side": "long",
        "size_usd": "3000",
        "collateral_usd": "300",
        "entry": "3.92",
        "leverage": "10",
        "liquidation_price": "3.57",
    },
    {
        "at_utc": "2026-01-01T12:00:00+00:00",
        "event": "LIQUIDATED",
        "market": "SUI",
        "side": "long",
        "mark": "3.565",
        "collateral_lost_usd": "300",
    },
    {"at_utc": "2026-01-02T00:00:00+00:00", "event": "DAY_ROLLED", "equity_usd": "9750.10"},
    {
        "at_utc": "2026-01-02T04:00:00+00:00",
        "event": "CLOSED",
        "market": "BTC",
        "side": "long",
        "exit": "92000",
        "pnl_usd": "88.89",
        "fees_usd": "3.10",
        "reason": "signal flipped",
    },
]


def _write(path: Path, events: list[dict[str, Any]], tail: str = "") -> Path:
    path.write_text("".join(json.dumps(e) + "\n" for e in events) + tail, encoding="utf-8")
    return path


def test_pairs_opens_with_closes_and_liquidations(tmp_path: Path) -> None:
    h = read_history(_write(tmp_path / "e.jsonl", EVENTS))
    closed, liq = h["trades"]  # newest first
    assert closed["market"] == "BTC" and closed["leverage"] == "5"
    assert closed["entry"] == "90000" and closed["exit"] == "92000"
    assert closed["pnl_usd"] == "85.79"  # after closing and borrow fees
    assert closed["liquidated"] is False and closed["reason"] == "signal flipped"
    assert liq["market"] == "SUI" and liq["liquidated"] is True
    assert liq["pnl_usd"] == "-300" and liq["exit"] == "3.565"
    assert h["open"] == {}
    assert [p["equity_usd"] for p in h["equity"]] == ["10000", "9750.10"]


def test_missing_log_and_torn_lines_do_not_fail(tmp_path: Path) -> None:
    empty = read_history(tmp_path / "none.jsonl")
    assert (empty["trades"], empty["equity"], empty["open"]) == ([], [], {})
    assert empty["ai"] == empty["take_profit_fills"] == []
    assert empty["ai_summary"] == {
        "asked": 0,
        "applied": 0,
        "refused": 0,
        "skipped": 0,
        "right": 0,
        "wrong": 0,
        "neutral": 0,
    }
    path = _write(tmp_path / "e.jsonl", EVENTS[:2], tail='{"at_utc": "2026-01-0')
    h = read_history(path)
    assert h["trades"] == [] and list(h["open"]) == ["BTC"]


def test_close_without_a_recorded_open_is_still_listed(tmp_path: Path) -> None:
    h = read_history(_write(tmp_path / "e.jsonl", EVENTS[-1:]))
    assert h["trades"][0]["market"] == "BTC" and "entry" not in h["trades"][0]


def test_with_history_extends_only_the_matching_open_position(tmp_path: Path) -> None:
    path = _write(tmp_path / "e.jsonl", EVENTS[:2])
    pos = {"market": "BTC", "side": "long", "size_usd": "4000", "collateral_usd": "800"}
    out = with_history({"positions": [{**pos, "entry_price": "90000"}]}, path)
    assert out is not None
    assert out["positions"][0]["liquidation_price"] == "73000.00"
    assert out["positions"][0]["leverage"] == "5" and out["trades"] == []
    # A position the log does not describe (different entry) gets no borrowed numbers.
    other = with_history({"positions": [{**pos, "entry_price": "91000"}]}, path)
    assert other is not None and "liquidation_price" not in other["positions"][0]
    assert with_history(None, path) is None


AI_EVENTS = [
    {
        "at_utc": "2026-12-11T10:00:00+00:00",
        "event": "TAKE_PROFIT",
        "market": "BTC",
        "side": "short",
        "step": 1,
        "exit": "46621",
        "pnl_usd": "20.24",
        "fees_usd": "0.34",
    },
    {
        "at_utc": "2026-12-11T10:02:00+00:00",
        "event": "AI_DECISION",
        "market": "BTC",
        "action": "take_profit",
        "applied": True,
        "refused": None,
        "close_pct": "25",
        "reason": "secure part",
        "price": "46774",
        "model": "panel",
    },
    {
        "at_utc": "2026-12-11T10:02:00+00:00",
        "event": "TAKE_PROFIT",
        "market": "BTC",
        "side": "short",
        "step": "AI",
        "exit": "46774",
        "pnl_usd": "14.55",
        "fees_usd": "0.27",
    },
    {
        "at_utc": "2026-12-11T10:02:00+00:00",
        "event": "AI_DECISION",
        "market": "SOL",
        "action": "skip",
        "applied": False,
        "refused": "skip only for an entry",
        "reason": "x",
    },
    {"at_utc": "2026-12-11T11:02:00+00:00", "event": "AI_DECISION_SKIPPED", "reason": "budget"},
    {
        "at_utc": "2026-12-11T16:02:00+00:00",
        "event": "AI_DECISION_GRADED",
        "market": "BTC",
        "decided_utc": "2026-12-11T10:02:00+00:00",
        "verdict": "right",
        "move_after": "0.4R",
    },
    {
        "at_utc": "2026-12-11T16:02:00+00:00",
        "event": "AI_DECISION_GRADED",
        "market": "ETH",
        "decided_utc": "2026-12-10T10:02:00+00:00",
        "verdict": "wrong",
        "move_after": "-0.3R",
    },
]


def test_ai_calls_grades_and_take_profit_fills_are_listed(tmp_path: Path) -> None:
    h = read_history(_write(tmp_path / "e.jsonl", EVENTS[:2] + AI_EVENTS))
    sol, btc = h["ai"]  # newest first; same time keeps reverse log order
    assert btc["action"] == "take_profit" and btc["applied"] is True
    assert btc["verdict"] == "right" and btc["move_after"] == "0.4R"
    assert sol["refused"] == "skip only for an entry" and "verdict" not in sol
    assert "model" not in btc  # only the fields the page shows
    # A grade whose call is older than the log (or past RECENT) still counts.
    assert h["ai_summary"] == {
        "asked": 2,
        "applied": 1,
        "refused": 1,
        "skipped": 1,
        "right": 1,
        "wrong": 1,
        "neutral": 0,
    }
    ai_fill, rule_fill = h["take_profit_fills"]
    assert (ai_fill["by"], ai_fill["net_usd"]) == ("AI", "14.28")
    assert (rule_fill["by"], rule_fill["step"], rule_fill["net_usd"]) == ("rule", 1, "19.90")
    out = with_history({"positions": []}, tmp_path / "e.jsonl")
    assert (
        out is not None and out["ai_summary"]["asked"] == 2 and len(out["take_profit_fills"]) == 2
    )


def test_recent_lists_are_capped(tmp_path: Path) -> None:
    from trader.perps.history import RECENT

    many = [
        {
            "at_utc": f"2026-12-11T10:{i // 60:02d}:{i % 60:02d}+00:00",
            "event": "AI_DECISION",
            "market": "BTC",
            "action": "hold",
            "applied": False,
            "refused": None,
        }
        for i in range(RECENT + 5)
    ]
    h = read_history(_write(tmp_path / "e.jsonl", many))
    assert len(h["ai"]) == RECENT and h["ai_summary"]["asked"] == RECENT + 5
    assert h["ai"][0]["at_utc"] == many[-1]["at_utc"]
