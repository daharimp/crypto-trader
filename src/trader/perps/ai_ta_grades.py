"""Grading of the AI technical analyst's reads (ADR-080, like ADR-060). Paper only.

After the same follow window as the other AI calls, the coin's move is measured in ATRs
scaled by the square root of the bars waited. A long or short bias is right when price moved
its way by a quarter of that unit, wrong when it moved a quarter the other way; a neutral
bias is right inside half a unit and wrong past one. Each indicator the analyst chose (menu
keys only) shares the verdict, so its track record shows which indicators have paid lately.
Nothing here changes a setting or a position.
"""

from __future__ import annotations

import math
from datetime import datetime
from typing import Any

from . import ta_menu
from .backtest import Bar
from .simulator import PaperPerpsAccount

RECENT = 8


def grade(p: dict[str, Any], after: list[Bar]) -> tuple[str, float]:
    """Right, wrong or neutral, and the move after the read in ATR-scaled units."""
    atr_v = float(p.get("atr") or 0)
    if atr_v <= 0 or not after:
        return "neutral", 0.0
    unit = atr_v * math.sqrt(len(after))
    move = (float(after[-1].close) - float(p["price"])) / unit
    if p["bias"] == "neutral":
        return ("right" if abs(move) < 0.5 else "wrong" if abs(move) > 1 else "neutral"), move
    signed = move if p["bias"] == "long" else -move
    if abs(signed) < 0.25:
        return "neutral", signed
    return ("right" if signed > 0 else "wrong"), signed


def grade_due(
    acct: PaperPerpsAccount,
    meta: dict[str, Any],
    bars: dict[str, list[Bar]],
    follow_bars: int,
    now: datetime,
) -> int:
    """Grade every pending read whose coin has closed ``follow_bars`` bars since."""
    pending: list[dict[str, Any]] = meta.get("ta_pending") or []
    mem = meta.setdefault("ta_memory", {"recent": [], "by_bias": {}, "by_indicator": {}})
    keep, graded = [], 0
    known = set(ta_menu.MENU_KEYS)
    for p in pending:
        try:
            start = datetime.fromisoformat(p["bar"])
            after = [b for b in bars.get(p["market"], []) if b.open_time_utc > start][:follow_bars]
            if len(after) < follow_bars:
                keep.append(p)
                continue
            verdict, move = grade(p, after)
        except (KeyError, TypeError, ValueError, AttributeError):
            continue  # Reason: a row from older or damaged state is dropped, never fatal.
        graded += 1
        acct._log(
            now,
            "TA_READ_GRADED",
            market=p["market"],
            bias=p["bias"],
            conviction=p.get("conviction"),
            indicators=p["indicators"],
            verdict=verdict,
            move_after_atr=round(move, 2),
            bars_after=follow_bars,
        )
        # Reason: only menu keys get a row, so free-text names cannot grow the memory forever.
        names = [n for n in p.get("indicators") or [] if n in known]
        for table, key in [("by_bias", p["bias"])] + [("by_indicator", n) for n in names]:
            row = mem[table].setdefault(str(key), {"right": 0, "wrong": 0, "neutral": 0})
            row[verdict] += 1
        mem["recent"].append(
            {
                "market": p["market"],
                "regime": p.get("regime"),
                "bias": p["bias"],
                "conviction": p.get("conviction"),
                "indicators": p["indicators"],
                "verdict": verdict,
                "move_after_atr": round(move, 2),
            }
        )
        del mem["recent"][:-RECENT]
    meta["ta_pending"] = keep
    return graded


def track_record(meta: dict[str, Any], follow_bars: int, timeframe: str) -> dict[str, Any] | None:
    """The analyst's graded history, or None before any read was graded."""
    mem = meta.get("ta_memory")
    if not mem or not mem.get("by_bias"):
        return None
    return {
        "how_graded": (
            f"each read checked {follow_bars} {timeframe} bars later; move measured in ATR x "
            "sqrt(bars): long/short right past +0.25 its way, wrong past 0.25 against; "
            "neutral right inside 0.5, wrong past 1. Each indicator you chose shares the verdict"
        ),
        "by_bias": mem["by_bias"],
        "by_indicator": mem["by_indicator"],
        "latest": mem["recent"],
    }


def safe_grade_due(
    acct: PaperPerpsAccount,
    meta: dict[str, Any],
    bars: dict[str, list[Bar]],
    follow_bars: int,
    now: datetime,
) -> int:
    """``grade_due`` that never raises: grading is bookkeeping, never a blocker."""
    try:
        return grade_due(acct, meta, bars, follow_bars, now)
    except Exception as exc:  # noqa: BLE001
        acct._log(now, "TA_READ_SKIPPED", reason=f"grading: {type(exc).__name__}")
        return 0
