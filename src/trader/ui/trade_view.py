"""One paper perps trade on its candles, with every AI call made on it (ADR-079).

Read-only. Built from the account's event log (the same lines ``trader.perps.history`` pairs
into trades) and public candles, for the dashboard's trade chart: the entry, the opening
stop, the take-profit ladder, each stop move, each partial take-profit, every AI call with its
grade, and the exit.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any

# Reason: these are the lines that belong to one trade; anything else in the log is not drawn.
_KINDS = ("OPENED", "TAKE_PROFIT", "CLOSED", "LIQUIDATED", "AI_DECISION")
# Candles shown either side of the trade, so the entry and exit are not on the chart's edge.
PAD = timedelta(hours=12)
# Kraken returns its newest 720 candles: 30 days of 1h. Older or longer trades use 4h.
HOURLY_SPAN = timedelta(days=25)


def _dec(x: Any) -> Decimal | None:
    try:
        return None if x is None else Decimal(str(x))
    except (InvalidOperation, ValueError):
        return None


def _s(x: Decimal | None) -> str | None:
    return None if x is None else str(x)


def _at(iso: str) -> datetime:
    t = datetime.fromisoformat(iso)
    return t if t.tzinfo else t.replace(tzinfo=UTC)


def find_trade(events: list[dict[str, Any]], market: str, opened_at: str) -> dict[str, Any] | None:
    """
    The events of one trade: its ``OPENED`` line and everything on that coin until it closed.

    Args:
        events (list[dict[str, Any]]): The account's events, oldest first.
        market (str): Coin, e.g. ``HYPE``.
        opened_at (str): ``at_utc`` of the trade's ``OPENED`` line.

    Returns:
        dict[str, Any] | None: ``{"opened": event, "events": [...], "closed": event | None}``,
        or None when no such opening is in the log.
    """
    start = None
    for i, e in enumerate(events):
        if e.get("event") == "OPENED" and e.get("market") == market and e["at_utc"] == opened_at:
            start = i
            break
    if start is None:
        return None
    out: list[dict[str, Any]] = []
    closed = None
    for e in events[start + 1 :]:
        if e.get("market") != market or e.get("event") not in _KINDS:
            continue
        if e["event"] == "OPENED":
            break  # Reason: a later trade on the same coin; this one's close line was lost.
        out.append(e)
        if e["event"] in ("CLOSED", "LIQUIDATED"):
            closed = e
            break
    return {"opened": events[start], "events": out, "closed": closed}


def _grades(events: list[dict[str, Any]], market: str) -> dict[str, dict[str, Any]]:
    """Grades of AI calls on ``market`` by the call's time (ADR-060)."""
    return {
        str(e.get("decided_utc")): {"verdict": e.get("verdict"), "move_after": e.get("move_after")}
        for e in events
        if e.get("event") == "AI_DECISION_GRADED" and e.get("market") == market
    }


def ladder_levels(
    side: str, entry: Decimal | None, stop: Decimal | None, ladder: list[dict[str, str]] | None
) -> list[dict[str, Any]]:
    """
    Take-profit prices: R is the distance from entry to the opening stop (simulator.tp_price).

    Args:
        side (str): ``long`` or ``short``.
        entry (Decimal | None): Entry price.
        stop (Decimal | None): Opening stop price.
        ladder (list[dict[str, str]] | None): ``settings_summary`` take-profits.

    Returns:
        list[dict[str, Any]]: ``[{"step", "at_r", "close_pct", "price"}]``; empty without a
        ladder, an entry or a stop.
    """
    if not ladder or entry is None or stop is None:
        return []
    sign = Decimal(1) if side == "long" else Decimal(-1)
    r = abs(entry - stop)
    return [
        {
            "step": i + 1,
            "at_r": t["at_r"],
            "close_pct": t["close_pct"],
            "price": str(entry + sign * Decimal(t["at_r"]) * r),
        }
        for i, t in enumerate(ladder)
    ]


def trade_markers(
    found: dict[str, Any], grades: dict[str, dict[str, Any]], levels: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """
    Everything that happened to the trade, oldest first, as points for the chart.

    A ladder step moves the stop: TP1 to about breakeven (the entry; the bot adds the fees),
    TP2 to TP1 (simulator._take_profits). An AI ``tighten_stop`` that was carried out moves it
    to the AI's price.

    Args:
        found (dict[str, Any]): ``find_trade`` output.
        grades (dict[str, dict[str, Any]]): ``_grades`` output.
        levels (list[dict[str, Any]]): ``ladder_levels`` output.

    Returns:
        list[dict[str, Any]]: ``[{"at_utc", "kind", "price", "text", ...}]``; ``kind`` is
        ``open``, ``take_profit``, ``stop_moved``, ``ai``, ``close`` or ``liquidated``.
    """
    o = found["opened"]
    out: list[dict[str, Any]] = [
        {
            "at_utc": o["at_utc"],
            "kind": "open",
            "price": o.get("entry"),
            "text": f"Opened {o.get('side')} at {o.get('entry')}",
        }
    ]
    for e in found["events"]:
        kind = e["event"]
        if kind == "TAKE_PROFIT":
            step = e.get("step")
            out.append(
                {
                    "at_utc": e["at_utc"],
                    "kind": "take_profit",
                    "price": e.get("exit"),
                    "by": "AI" if step == "AI" else "rule",
                    "step": step,
                    "net_usd": _s(_net(e)),
                    "text": "AI banked part" if step == "AI" else f"Take-profit {step}",
                }
            )
            moved = None
            if step == 1:
                moved = o.get("entry")
            elif step == 2 and levels:
                moved = levels[0]["price"]
            if moved is not None:
                out.append(
                    {
                        "at_utc": e["at_utc"],
                        "kind": "stop_moved",
                        "price": moved,
                        "by": "rule",
                        "text": "Stop moved to about breakeven"
                        if step == 1
                        else "Stop moved to TP1",
                    }
                )
        elif kind == "AI_DECISION":
            g = grades.get(e["at_utc"], {})
            out.append(
                {
                    "at_utc": e["at_utc"],
                    "kind": "ai",
                    "price": e.get("price"),
                    "action": e.get("action"),
                    "applied": bool(e.get("applied")),
                    "refused": e.get("refused"),
                    "reason": e.get("reason"),
                    "close_pct": e.get("close_pct"),
                    "stop_price": e.get("stop_price"),
                    "model": e.get("model"),
                    "verdict": g.get("verdict"),
                    "move_after": g.get("move_after"),
                    "text": f"AI: {e.get('action')}",
                }
            )
            tightened = e.get("action") == "tighten_stop" and e.get("applied")
            # ADR-108: a bank can move the stop too, and says so.
            if (tightened or e.get("stop_moved")) and e.get("stop_price"):
                out.append(
                    {
                        "at_utc": e["at_utc"],
                        "kind": "stop_moved",
                        "price": e["stop_price"],
                        "by": "AI",
                        "text": "AI tightened the stop",
                    }
                )
        elif kind in ("CLOSED", "LIQUIDATED"):
            liq = kind == "LIQUIDATED"
            out.append(
                {
                    "at_utc": e["at_utc"],
                    "kind": "liquidated" if liq else "close",
                    "price": e.get("mark") if liq else e.get("exit"),
                    "reason": "liquidated" if liq else e.get("reason"),
                    "net_usd": None if liq else _s(_net(e)),
                    "text": "Liquidated" if liq else f"Closed ({e.get('reason')})",
                }
            )
    return out


def _net(e: dict[str, Any]) -> Decimal | None:
    pnl, fees = _dec(e.get("pnl_usd")), _dec(e.get("fees_usd"))
    return None if pnl is None or fees is None else pnl - fees


def candle_window(opened_at: str, closed_at: str | None, now: datetime) -> tuple[str, int, int]:
    """
    Which candles to draw: 1h for a recent, short trade, else 4h; padded either side.

    Args:
        opened_at (str): Trade open time (ISO).
        closed_at (str | None): Close time, or None while open.
        now (datetime): Current time (UTC).

    Returns:
        tuple[str, int, int]: ``(timeframe, from_ms, to_ms)``.
    """
    start = _at(opened_at) - PAD
    end = min(now, _at(closed_at) + PAD) if closed_at else now
    tf = "1h" if now - start <= HOURLY_SPAN else "4h"
    return tf, int(start.timestamp() * 1000), int(end.timestamp() * 1000)


def trade_payload(
    events: list[dict[str, Any]],
    market: str,
    opened_at: str,
    rows: Any,
    ladder: list[dict[str, str]] | None,
    stop_now: str | None = None,
    now: datetime | None = None,
) -> dict[str, Any] | None:
    """
    Everything the trade chart needs.

    Args:
        events (list[dict[str, Any]]): The account's events, oldest first.
        market (str): Coin.
        opened_at (str): ``at_utc`` of the trade's opening.
        rows (Callable[[str], list[list[float]]]): Candle rows for a timeframe,
            ``[[ms, o, h, l, c, v], ...]``.
        ladder (list[dict[str, str]] | None): The account's take-profit ladder now.
        stop_now (str | None): The open position's stop now (state file), if still open.
        now (datetime | None): Current time; defaults to now (UTC).

    Returns:
        dict[str, Any] | None: ``market, side, opened_at, closed_at, entry, stop, liquidation,
        stop_now, levels, markers, timeframe, candles``; None when the trade is not in the log.
    """
    found = find_trade(events, market, opened_at)
    if found is None:
        return None
    o, closed = found["opened"], found["closed"]
    entry, stop = _dec(o.get("entry")), _dec(o.get("stop_price"))
    levels = ladder_levels(str(o.get("side")), entry, stop, ladder)
    markers = trade_markers(found, _grades(events, market), levels)
    tf, lo, hi = candle_window(
        opened_at, closed["at_utc"] if closed else None, now or datetime.now(UTC)
    )
    candles = [
        [int(r[0]), float(r[1]), float(r[2]), float(r[3]), float(r[4])]
        for r in rows(tf)
        if lo <= int(r[0]) <= hi
    ]
    return {
        "market": market,
        "side": o.get("side"),
        "size_usd": o.get("size_usd"),
        "collateral_usd": o.get("collateral_usd"),
        "opened_at": o["at_utc"],
        "closed_at": closed["at_utc"] if closed else None,
        "entry": o.get("entry"),
        "stop": o.get("stop_price"),
        "liquidation": o.get("liquidation_price"),
        "stop_now": None if closed else stop_now,
        "levels": levels,
        "markers": markers,
        "timeframe": tf,
        "candles": candles,
    }
