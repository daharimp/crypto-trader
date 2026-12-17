"""Read-only history of the forward paper perps session, rebuilt from its event log (ADR-031).

The session appends one JSON line per account event. This module pairs each ``OPENED`` with
the ``CLOSED`` or ``LIQUIDATED`` that ended it, and lists the equity the account recorded at
its start and at each day change. It never writes, and it never needs the perps parameters.
"""

from __future__ import annotations

import json
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

# Reason: the dashboard reads this file on every refresh; a few events are written per hour,
# so 4 MB is years of history, and the cap keeps one request from reading without bound.
MAX_BYTES = 4_000_000
_OPEN_KEYS = ("size_usd", "collateral_usd", "entry", "leverage", "liquidation_price")
# The dashboard's AI page lists the newest calls and partial take-profits (ADR-059, ADR-060).
RECENT = 60
_AI_KEYS = ("market", "action", "applied", "refused", "reason", "close_pct", "price", "stop_price")


def _events(events_path: Path) -> list[dict[str, Any]]:
    if not events_path.exists():
        return []
    with events_path.open("rb") as f:
        f.seek(0, 2)
        size = f.tell()
        f.seek(max(0, size - MAX_BYTES))
        raw = f.read().decode("utf-8", errors="replace")
    lines = raw.splitlines()
    if size > MAX_BYTES:
        lines = lines[1:]  # the first line may be cut in half
    out: list[dict[str, Any]] = []
    for line in lines:
        try:
            e = json.loads(line)
        except json.JSONDecodeError:
            continue  # a half-written last line must not hide the rest
        if isinstance(e, dict) and "event" in e and "at_utc" in e:
            out.append(e)
    return out


def read_events(events_path: Path) -> list[dict[str, Any]]:
    """
    The session's events, oldest first, read the same capped way as the history.

    Args:
        events_path (Path): The session's event log.

    Returns:
        list[dict[str, Any]]: Parsed events; a missing log gives none.
    """
    return _events(events_path)


def _net(pnl: Any, fees: Any) -> str | None:
    try:
        return str(Decimal(str(pnl)) - Decimal(str(fees)))
    except (InvalidOperation, TypeError):
        return None


def _plus(net: str | None, partial: Decimal) -> str | None:
    return None if net is None else str(Decimal(net) + partial) if partial else net


def read_history(events_path: Path) -> dict[str, Any]:
    """
    Closed trades, recorded equity points and open-position details from the event log.

    Args:
        events_path (Path): The session's ``perps-paper-events.jsonl``.

    Returns:
        dict[str, Any]: ``trades`` (newest first; ``pnl_usd`` is after closing and borrow
        fees and includes any take-profits taken along the way (ADR-045), and a liquidation
        loses the whole collateral), ``equity`` (oldest first, one
        point at the start and one per day change) and ``open`` (per market: the leverage
        and liquidation price recorded when the position opened).
    """
    opened: dict[str, dict[str, Any]] = {}
    trades: list[dict[str, Any]] = []
    equity: list[dict[str, Any]] = []
    events = _events(events_path)
    for e in events:
        kind, market = e["event"], e.get("market")
        if kind == "ACCOUNT_STARTED":
            equity.append({"at_utc": e["at_utc"], "equity_usd": e.get("cash_usd")})
        elif kind == "DAY_ROLLED":
            equity.append({"at_utc": e["at_utc"], "equity_usd": e.get("equity_usd")})
        elif kind == "OPENED" and market:
            opened[market] = {
                "market": market,
                "side": e.get("side"),
                "opened_at": e["at_utc"],
                **{k: e.get(k) for k in _OPEN_KEYS},
            }
        elif kind == "TAKE_PROFIT" and market and market in opened:
            # ADR-045: a partial close; its net is added to the trade when the rest closes.
            o = opened[market]
            part = _net(e.get("pnl_usd"), e.get("fees_usd"))
            o["take_profits"] = o.get("take_profits", 0) + 1
            o["_partial"] = str(Decimal(o.get("_partial", "0")) + Decimal(part or "0"))
        elif kind in ("CLOSED", "LIQUIDATED") and market:
            o = opened.pop(market, {"market": market, "side": e.get("side")})
            partial = Decimal(o.pop("_partial", "0"))
            liquidated = kind == "LIQUIDATED"
            lost = e.get("collateral_lost_usd")
            trades.append(
                {
                    **o,
                    "closed_at": e["at_utc"],
                    "exit": e.get("mark") if liquidated else e.get("exit"),
                    "pnl_usd": _plus(
                        (None if lost is None else str(-Decimal(str(lost))))
                        if liquidated
                        else _net(e.get("pnl_usd"), e.get("fees_usd")),
                        partial,
                    ),
                    "reason": "liquidated" if liquidated else e.get("reason"),
                    "liquidated": liquidated,
                }
            )
    trades.reverse()
    return {"trades": trades, "equity": equity, "open": opened, **_ai_history(events)}


def _ai_history(events: list[dict[str, Any]]) -> dict[str, Any]:
    """
    The AI step's calls, their grades and the partial take-profits, for the dashboard.

    Args:
        events (list[dict[str, Any]]): The session's events, oldest first.

    Returns:
        dict[str, Any]: ``ai`` (newest first, at most ``RECENT``; each call with its
        ``verdict`` and ``move_after`` once graded), ``ai_summary`` (counts over the whole
        log: asked, applied, refused, skipped and right / wrong / neutral grades) and
        ``take_profit_fills`` (newest first, at most ``RECENT``; ``by`` is ``rule`` for a
        ladder step and ``AI`` for a call; ``net_usd`` is after fees).
    """
    calls: list[dict[str, Any]] = []
    by_key: dict[tuple[str, str], dict[str, Any]] = {}
    fills: list[dict[str, Any]] = []
    summary = {"asked": 0, "applied": 0, "refused": 0, "skipped": 0}
    grades = {"right": 0, "wrong": 0, "neutral": 0}
    for e in events:
        kind = e["event"]
        if kind == "AI_DECISION":
            call = {"at_utc": e["at_utc"], **{k: e.get(k) for k in _AI_KEYS}}
            calls.append(call)
            by_key[(e["at_utc"], str(e.get("market")))] = call
            summary["asked"] += 1
            summary["applied"] += bool(e.get("applied"))
            summary["refused"] += e.get("refused") is not None
        elif kind == "AI_DECISION_SKIPPED":
            summary["skipped"] += 1
        elif kind == "AI_DECISION_GRADED":
            verdict = e.get("verdict")
            if verdict in grades:
                grades[verdict] += 1
            # Reason: the grade names the call by its time and coin (ADR-060).
            graded = by_key.get((str(e.get("decided_utc")), str(e.get("market"))))
            if graded is not None:
                graded["verdict"], graded["move_after"] = verdict, e.get("move_after")
        elif kind == "TAKE_PROFIT" and e.get("market"):
            step = e.get("step")
            fills.append(
                {
                    "at_utc": e["at_utc"],
                    "market": e["market"],
                    "side": e.get("side"),
                    "by": "AI" if step == "AI" else "rule",
                    "step": step,
                    "exit": e.get("exit"),
                    "net_usd": _net(e.get("pnl_usd"), e.get("fees_usd")),
                }
            )
    return {
        "ai": calls[::-1][:RECENT],
        "ai_summary": {**summary, **grades},
        "take_profit_fills": fills[::-1][:RECENT],
    }


def with_history(status: dict[str, Any] | None, events_path: Path) -> dict[str, Any] | None:
    """
    Add the history to a session summary for the dashboard.

    Args:
        status (dict[str, Any] | None): ``trader.perps.session.read_status`` output.
        events_path (Path): The session's event log.

    Returns:
        dict[str, Any] | None: The summary with ``trades`` and ``equity``, and each open
        position extended with ``leverage``, ``liquidation_price`` and ``opened_at`` when the
        log has its opening; None when no session has run.
    """
    if status is None:
        return None
    h = read_history(events_path)
    positions = []
    for p in status.get("positions", []):
        o = h["open"].get(p["market"])
        # Reason: only attach the recorded opening if it is this position, not an older one
        # on the same market whose close line was lost.
        same = o is not None and o.get("entry") == p.get("entry_price")
        extra = {k: o[k] for k in ("leverage", "liquidation_price", "opened_at")} if same else {}
        positions.append({**p, **extra})
    extra_keys = ("trades", "equity", "ai", "ai_summary", "take_profit_fills")
    return {**status, "positions": positions, **{k: h[k] for k in extra_keys}}
