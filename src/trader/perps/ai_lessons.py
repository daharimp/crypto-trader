"""The AI step learns from its own calls (ADR-060). Paper only.

Every call the AI step makes that code allowed (acted on, or journaled in shadow mode) is
kept as pending in the run's state. Once ``follow_bars`` more bars of that coin have closed,
it is graded against what the price did next:

* ``take_profit`` / ``close``: right when the price then moved against the old position
  (banking beat holding), wrong when it moved on in its favour;
* ``tighten_stop``: right when the new stop was hit and the price ended beyond it (the stop
  saved money), wrong when it was hit and the price came back past the decision price;
  otherwise not yet decisive (neutral);
* ``skip``: right when the skipped entry would have lost, wrong when it would have won;
* ``enter`` and ``hold``: right when the price moved the position's (or entry's) way.

A move smaller than a quarter of R (or 0.5% when R is unknown) is neutral. Each grade is
journaled (``AI_DECISION_GRADED``), so the daily review can read it, and the run keeps a
short memory: the latest graded calls and a right/wrong/neutral tally per action, where calls
of one bar with the same action, side and verdict count once (ADR-070). The next
request carries that memory as ``your_track_record``. Nothing here changes a setting.
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Any

from .backtest import Bar
from .simulator import PaperPerpsAccount

MAX_PENDING = 200
RECENT = 8
NEUTRAL_R = Decimal("0.25")
NEUTRAL_PCT = Decimal("0.005")


def remember(meta: dict[str, Any], event: dict[str, Any], bar_open: datetime) -> None:
    """
    Keep one allowed AI call as pending, to be graded later.

    Args:
        meta (dict[str, Any]): The session's saved facts (``ai_pending`` is updated).
        event (dict[str, Any]): Its ``AI_DECISION`` event (needs ``price`` and ``side``).
        bar_open (datetime): Open time of the bar the decision was taken on.
    """
    if event.get("refused") or event.get("price") is None or event.get("side") is None:
        return
    pending = meta.setdefault("ai_pending", [])
    pending.append(
        {
            "bar": bar_open.isoformat(),
            "at_utc": event["at_utc"],
            **{
                k: event.get(k)
                for k in ("market", "action", "side", "price", "r_unit", "stop_price", "reason")
            },
            "applied": bool(event.get("applied")),
        }
    )
    # Reason: a call that can never be graded (its coin stopped trading) must not pile up.
    del pending[:-MAX_PENDING]


def _grade(p: dict[str, Any], after: list[Bar]) -> tuple[str, Decimal]:
    """Right, wrong or neutral, and the move after the call in R (or % when R is unknown)."""
    sign = Decimal(1) if p["side"] == "long" else Decimal(-1)
    p0, p1 = Decimal(p["price"]), after[-1].close
    unit = Decimal(p["r_unit"]) if p.get("r_unit") else None
    move = (p1 - p0) * sign / unit if unit else (p1 - p0) * sign / p0
    small = NEUTRAL_R if unit else NEUTRAL_PCT
    action = p["action"]
    if action == "tighten_stop" and p.get("stop_price") is not None:
        stop = Decimal(p["stop_price"])
        hit = any(((b.low if sign > 0 else b.high) - stop) * sign <= 0 for b in after)
        if not hit:
            return "neutral", move
        return ("right" if (p1 - stop) * sign <= 0 else "wrong" if move > 0 else "neutral"), move
    if abs(move) < small:
        return "neutral", move
    gained = move > 0
    if action in ("take_profit", "close", "skip"):
        return ("wrong" if gained else "right"), move
    return ("right" if gained else "wrong"), move


def grade_due(
    acct: PaperPerpsAccount,
    meta: dict[str, Any],
    bars: dict[str, list[Bar]],
    follow_bars: int,
    now: datetime,
) -> int:
    """
    Grade every pending call whose coin has closed ``follow_bars`` bars since; journal each.

    Args:
        acct (PaperPerpsAccount): The account (grades are journaled into its events).
        meta (dict[str, Any]): The session's saved facts (``ai_pending``, ``ai_memory``).
        bars (dict[str, list[Bar]]): Completed bars per market, oldest first.
        follow_bars (int): Bars to wait after a call.
        now (datetime): Event time.

    Returns:
        int: How many calls were graded.
    """
    pending: list[dict[str, Any]] = meta.get("ai_pending") or []
    mem = meta.setdefault("ai_memory", {"recent": [], "tally": {}})
    keep, graded = [], 0
    # Reason: calls of one bar with the same action, side and verdict were decided by one
    # market move; ten holds graded wrong by one bounce taught the model to cut ten trends on
    # 2026-12-14 (ADR-070). Each call is still journaled; the memory counts the group once.
    groups: dict[tuple[str, str, str, str], dict[str, Any]] = {}
    for p in pending:
        series = bars.get(p["market"], [])
        start = datetime.fromisoformat(p["bar"])
        after = [b for b in series if b.open_time_utc > start][:follow_bars]
        if len(after) < follow_bars:
            keep.append(p)
            continue
        verdict, move = _grade(p, after)
        graded += 1
        unit = "R" if p.get("r_unit") else "%"
        shown = move if unit == "R" else move * 100
        acct._log(
            now,
            "AI_DECISION_GRADED",
            market=p["market"],
            action=p["action"],
            decided_utc=p["at_utc"],
            applied=p["applied"],
            verdict=verdict,
            move_after=f"{shown:.2f}{unit}",
            bars_after=follow_bars,
        )
        key = (p["bar"], p["action"], str(p.get("side")), verdict)
        g = groups.setdefault(
            key,
            {
                "markets": [],
                "action": p["action"],
                "verdict": verdict,
                "move_after": f"{shown:.2f}{unit}",
                "reason": (p.get("reason") or "")[:120],
            },
        )
        g["markets"].append(p["market"])
    for g in groups.values():
        row = mem["tally"].setdefault(g["action"], {"right": 0, "wrong": 0, "neutral": 0})
        row[g["verdict"]] += 1
        markets = g.pop("markets")
        mem["recent"].append({"market": ", ".join(markets), "calls": len(markets), **g})
        del mem["recent"][:-RECENT]
    meta["ai_pending"] = keep
    return graded


def track_record(
    meta: dict[str, Any], follow_bars: int, timeframe: str = "bars"
) -> dict[str, Any] | None:
    """The memory handed to the model, or None before any call was graded."""
    mem = meta.get("ai_memory")
    if not mem or not mem.get("tally"):
        return None
    return {
        "how_graded": (
            f"each of your past calls checked {follow_bars} {timeframe} bars later; calls of "
            "one bar decided by one market move count once: take_profit/close/skip "
            "are right when price then went against the position, hold/enter/tighten_stop "
            "when the call paid off; moves under 0.25R are neutral"
        ),
        "tally_by_action": mem["tally"],
        "latest": mem["recent"],
    }
