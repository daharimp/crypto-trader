"""Weekly strategy audit (ADR-073): the week against its alternatives. Paper only.

Once a week, per paper perps account:

* **Actual week** from its event and equity logs: return, closed trades, win rate, net P&L,
  and how trades ended.
* **Rules-only replay** of the current settings from the same start (``audit_replay``), so
  the gap between the two is what the AI step and live timing changed this week.
* **Alternatives** (``audit_replay.variants``: stop width, no ladder, one coin fewer), each
  replayed from flat over the long window; the last ``short_days`` of that same replay are
  "this week".
* **After the exit**: for every trade closed this week, what the price did over the next
  ``after_hours`` hours (stopped then recovered, left money on the table, or a good exit).
  The per-trade reviews and the AI grades (ADR-045, ADR-060) stop at the exit or grade only
  AI calls, so rule exits were never checked against what came next.

The pre-registered rule picks at most one alternative (``pick``). Every alternative changes a
risk value or the coin list, so the audit proposes it to the owner and applies nothing.
"""

from __future__ import annotations

import bisect
from collections import Counter
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any

from .audit_replay import ReplayResult
from .trade_log import perps_trades

# The pre-registered rule (ADR-073). An alternative is proposed only when, over the long
# window, it beats the current settings by at least MIN_GAIN_PTS points of return, is not
# worse in the last week, has at least MIN_TRADES closed trades, and its worst drawdown is
# at most MAX_EXTRA_DD_PTS points deeper, and it is not worse in either half of the window.
# Reason: about ten alternatives are tried each week, so one beating the current settings
# by luck is likely; the halves test and the margin make a lucky pick less likely.
MIN_GAIN_PTS = Decimal(2)
MIN_TRADES = 10
MAX_EXTRA_DD_PTS = Decimal(2)
AFTER_HOURS = 24
ONE_R_PCT_FALLBACK = 0.01


def pct(a: Decimal, b: Decimal) -> Decimal:
    """Return from ``a`` to ``b`` in %, to two places (0 when ``a`` is 0)."""
    return ((b / a - 1) * 100).quantize(Decimal("0.01")) if a else Decimal(0)


def _within(t: str, since: datetime, until: datetime) -> bool:
    return since <= datetime.fromisoformat(t) <= until


def trade_stats(trades: list[dict[str, Any]]) -> dict[str, Any]:
    """Count, wins, win rate, net P&L and exit reasons of closed trades."""
    wins = sum(1 for t in trades if (t.get("net_pnl_usd") or 0) > 0)
    return {
        "closed_trades": len(trades),
        "wins": wins,
        "win_rate_pct": round(wins / len(trades) * 100, 1) if trades else None,
        "net_pnl_usd": round(sum(t.get("net_pnl_usd") or 0 for t in trades), 2),
        "exit_reasons": dict(Counter(t.get("exit_reason") for t in trades)),
    }


def actual_week(
    account: str,
    events: list[dict[str, Any]],
    equity: list[dict[str, Any]],
    since: datetime,
    until: datetime,
) -> dict[str, Any]:
    """
    What the live paper account did between ``since`` and ``until``.

    Args:
        account (str): Account name.
        events (list[dict[str, Any]]): Its event log, oldest first.
        equity (list[dict[str, Any]]): Its per-bar equity log, oldest first.
        since (datetime): Window start (UTC).
        until (datetime): Window end (UTC).

    Returns:
        dict[str, Any]: Window actually covered, return, and trade stats.
    """
    pts = [p for p in equity if _within(p["at_utc"], since, until)]
    trades = [t for t in perps_trades(events, account) if _within(t["closed_at_utc"], since, until)]
    out: dict[str, Any] = {"trades": trades, **trade_stats(trades)}
    if len(pts) >= 2:
        a, b = Decimal(pts[0]["equity_usd"]), Decimal(pts[-1]["equity_usd"])
        out.update(
            from_utc=pts[0]["at_utc"],
            to_utc=pts[-1]["at_utc"],
            start_equity_usd=str(a),
            end_equity_usd=str(b),
            return_pct=str(pct(a, b)),
        )
    return out


def run_start(events: list[dict[str, Any]]) -> datetime | None:
    """Time of the run's ``ACCOUNT_STARTED`` event, if the log has one."""
    for e in events:
        if e.get("event") == "ACCOUNT_STARTED":
            return datetime.fromisoformat(e["at_utc"])
    return None


def _first_touch(
    bars: list[list[float]], side: int, up_level: float, down_level: float
) -> str | None:
    """Which level the price reached first (``for``/``against``/``neither``/None if unclear)."""
    for b in bars:
        hi, lo = float(b[2]), float(b[3])
        fav = hi >= up_level if side > 0 else lo <= up_level
        adv = lo <= down_level if side > 0 else hi >= down_level
        if fav and adv:
            return None  # Reason: one hourly bar cannot tell which came first.
        if fav:
            return "for"
        if adv:
            return "against"
    return "neither"


def after_exit(
    trade: dict[str, Any], hourly: list[list[float]], hours: int = AFTER_HOURS
) -> dict[str, Any]:
    """
    What the price did after one trade closed.

    Args:
        trade (dict[str, Any]): A closed trade from ``perps_trades``.
        hourly (list[list[float]]): The coin's completed 1h candles ``[ms, o, h, l, c, ...]``.
        hours (int): How long to follow the price after the exit.

    Returns:
        dict[str, Any]: ``verdict`` (``stopped_then_recovered``, ``stop_held``,
        ``left_on_table``, ``good_exit``, ``neutral`` or ``not_yet``) and the move after the
        exit in R.
    """
    entry, exit_ = trade.get("entry"), trade.get("exit")
    side = 1 if trade.get("side") == "long" else -1
    if not entry or not exit_:
        return {"verdict": "not_yet", "note": "no entry or exit price"}
    stop = trade.get("stop_at_entry")
    r = abs(entry - stop) if stop else entry * ONE_R_PCT_FALLBACK
    closed_ms = datetime.fromisoformat(trade["closed_at_utc"]).timestamp() * 1000
    opens = [r_[0] for r_ in hourly]
    i = bisect.bisect_left(opens, closed_ms)
    bars = hourly[i : i + hours]
    if len(bars) < hours:
        return {"verdict": "not_yet", "note": f"only {len(bars)} of {hours} hours since the exit"}
    last = float(bars[-1][4])
    move_r = round((last - exit_) * side / r, 2)
    out: dict[str, Any] = {"move_after_r": move_r, "r_from_stop": bool(stop)}
    if trade.get("exit_reason") in ("STOP_LOSS", "LIQUIDATED"):
        back = any((float(b[2]) >= entry) if side > 0 else (float(b[3]) <= entry) for b in bars)
        out["verdict"] = "stopped_then_recovered" if back else "stop_held"
        return out
    first = _first_touch(bars, side, exit_ + side * r, exit_ - side * r)
    out["verdict"] = {"for": "left_on_table", "against": "good_exit"}.get(first or "", "neutral")
    return out


def after_exit_summary(checks: list[dict[str, Any]]) -> dict[str, int]:
    """How many trades got each after-exit verdict."""
    return dict(Counter(c["verdict"] for c in checks))


def variant_row(
    name: str, change: str, res: ReplayResult, short_from: datetime, mid: datetime | None = None
) -> dict[str, Any]:
    """
    One alternative's numbers: return over the window, each half of it and the last week,
    worst drawdown, trades and win rate.

    Args:
        name (str): Short name.
        change (str): What it changes, in words.
        res (ReplayResult): Its replay.
        short_from (datetime): Start of "this week".
        mid (datetime | None): Middle of the window (halves are left out when None).

    Returns:
        dict[str, Any]: The row.
    """
    wk_start = res.equity_at(short_from)
    # Reason: a trade's ladder partials count with its final close, so a win is a whole trade
    # that made money after fees, not a final close that did.
    trades = perps_trades(res.events, name)
    wins = sum(1 for t in trades if t["net_pnl_usd"] > 0)
    halves: dict[str, Any] = {}
    if mid is not None:
        at_mid = res.equity_at(mid)
        halves = {
            "first_half_return_pct": pct(res.start_equity_usd, at_mid),
            "second_half_return_pct": pct(at_mid, res.end_equity_usd),
        }
    return {
        "name": name,
        "change": change,
        "return_pct": pct(res.start_equity_usd, res.end_equity_usd),
        "week_return_pct": pct(wk_start, res.end_equity_usd),
        "max_drawdown_pct": res.max_drawdown_pct,
        "closed_trades": len(trades),
        "week_closed_trades": len(res.closed(short_from)),
        "win_rate_pct": round(wins / len(trades) * 100, 1) if trades else None,
        **halves,
    }


def _halves_hold(r: dict[str, Any], base: dict[str, Any]) -> bool:
    """Not worse than the current settings in either half of the window (when measured)."""
    keys = ("first_half_return_pct", "second_half_return_pct")
    return all(k not in r or k not in base or r[k] >= base[k] for k in keys)


def pick(rows: list[dict[str, Any]]) -> tuple[dict[str, Any] | None, str]:
    """
    Apply the pre-registered rule to the variant rows (``current`` must be one of them).

    Args:
        rows (list[dict[str, Any]]): From ``variant_row``.

    Returns:
        tuple[dict[str, Any] | None, str]: The one alternative to propose (or None) and why.
    """
    base = next(r for r in rows if r["name"] == "current")
    passed = []
    for r in rows:
        if r["name"] == "current":
            continue
        gain = r["return_pct"] - base["return_pct"]
        r["gain_vs_current_pts"] = gain
        ok = (
            gain >= MIN_GAIN_PTS
            and r["week_return_pct"] >= base["week_return_pct"]
            and r["closed_trades"] >= MIN_TRADES
            and r["max_drawdown_pct"] <= base["max_drawdown_pct"] + MAX_EXTRA_DD_PTS
            and _halves_hold(r, base)
        )
        r["passes_rule"] = ok
        if ok:
            passed.append(r)
    if not passed:
        return None, (
            f"no alternative beat the current settings by {MIN_GAIN_PTS}+ points over the "
            f"long window without doing worse this week or in either half, with "
            f"{MIN_TRADES}+ trades and no more than {MAX_EXTRA_DD_PTS} points deeper drawdown: "
            "keep the current settings"
        )
    best = max(passed, key=lambda r: r["gain_vs_current_pts"])
    return best, (
        f"{best['change']}: {best['return_pct']}% vs {base['return_pct']}% over the long "
        f"window, {best['week_return_pct']}% vs {base['week_return_pct']}% this week, "
        f"drawdown {best['max_drawdown_pct']}% vs {base['max_drawdown_pct']}%, "
        f"{best['closed_trades']} trades"
    )


def moonbot_week(events: list[dict[str, Any]], since: datetime, until: datetime) -> dict[str, Any]:
    """Moonbot's closed trades in the window, from its journal (its own format, ADR-069)."""
    closed = [e for e in events if e.get("type") == "CLOSED" and _within(e["ts"], since, until)]
    wins = sum(1 for e in closed if (e.get("pnl_usd") or 0) > 0)
    return {
        "closed_trades": len(closed),
        "wins": wins,
        "win_rate_pct": round(wins / len(closed) * 100, 1) if closed else None,
        "net_pnl_usd": round(sum(e.get("pnl_usd") or 0 for e in closed), 2),
        "exit_reasons": dict(Counter(e.get("reason") for e in closed)),
        "rugs": sum(1 for e in closed if e.get("reason") == "rug"),
        "skipped": dict(
            Counter(
                e.get("reason")
                for e in events
                if e.get("type") == "SKIPPED" and _within(e["ts"], since, until)
            )
        ),
    }


def window(end: datetime, days: int, not_before: datetime | None = None) -> datetime:
    """Start of a ``days``-long window ending at ``end``, never before ``not_before``."""
    start = end - timedelta(days=days)
    return max(start, not_before) if not_before else start
