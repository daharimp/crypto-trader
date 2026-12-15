"""Moonbot account for the dashboard (ADR-067): reads what the meme paper bot saved, never more.

Moonbot (ADR-069) writes its totals to ``state/moonbot-summary.json`` and its journal to
``logs/moonbot-events.jsonl``. This module reads both, read-only, and shapes them like the
other paper accounts: value, starting amount, a value line from closed trades, open positions
with their stop and an estimated gain at the recorder's latest price, and closed trades.
Simulated money only; nothing here can trade.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

JOURNAL_LINES = 5000  # newest journal lines read for trades and the value line
TRADES_SHOWN = 300


def _tail(path: Path, n: int) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    out: list[dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8").splitlines()[-n:]:
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict):
            out.append(row)
    return out


def starting_balance(config: Path) -> float | None:
    """
    The owner-approved starting balance from ``configs/meme/moonbot.yaml``, or None.

    Args:
        config (Path): The Moonbot settings file.

    Returns:
        float | None: The value when its status is ``approved``; None when missing, TBD or
        unreadable (the page then shows no "since start" figures).
    """
    from trader.meme.params import load_moonbot_file

    try:
        entry = load_moonbot_file(config).risk["starting_balance_usd"]
        return float(entry.value) if entry.status == "approved" else None
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None


def moonbot_payload(
    summary_path: Path,
    journal_path: Path,
    start_usd: float | None,
    names: Callable[[str], str] = lambda pool: "",
    price: Callable[[str], float | None] = lambda pool: None,
    state_path: Path | None = None,
) -> dict[str, Any] | None:
    """
    Moonbot's account for the page, or None before its first run.

    Args:
        summary_path (Path): ``state/moonbot-summary.json``.
        journal_path (Path): ``logs/moonbot-events.jsonl``.
        start_usd (float | None): Approved starting balance.
        names (Callable): Pool address to coin name (from the recorder's log), or "".
        price (Callable): Pool address to the recorder's latest price, or None.
        state_path (Path | None): ``state/moonbot.json``; when it exists without a summary,
            a new run is still replaying the recorder's history.

    Returns:
        dict[str, Any] | None: Totals, ``equity`` points, ``positions`` and ``trades``;
        ``{"starting": True, ...}`` while a new run has no summary yet; None before any run.
    """
    if not summary_path.is_file():
        if state_path is None or not state_path.is_file():
            return None
        # Reason: a new run (e.g. after a settings version change archived the old one)
        # writes its summary only once it has replayed the recorder's history.
        try:
            run = json.loads(state_path.read_text(encoding="utf-8"))
        except ValueError:
            run = {}
        started = run.get("run_start") if isinstance(run, dict) else None
        return {"starting": True, "started_at": started, "start_equity_usd": start_usd}
    s = json.loads(summary_path.read_text(encoding="utf-8"))
    rows = _tail(journal_path, JOURNAL_LINES)
    run_start = str(s.get("run_start") or "")
    # Reason: a restart replays the run from its start, so only this run's rows count.
    rows = [r for r in rows if str(r.get("ts", "")) >= run_start]
    closed = [r for r in rows if r.get("type") == "CLOSED"]
    opened = {r.get("pool"): r for r in rows if r.get("type") == "OPENED"}
    points: list[dict[str, Any]] = []
    if start_usd is not None and run_start:
        value = start_usd
        points.append({"at_utc": run_start, "equity_usd": round(value, 2)})
        for r in closed:
            value += float(r.get("pnl_usd") or 0.0)
            points.append({"at_utc": r.get("ts"), "equity_usd": round(value, 2)})
    positions = []
    for p in s.get("open") or []:
        pool = str(p.get("pool"))
        now = price(pool)
        tokens, cost = float(p.get("tokens") or 0.0), float(p.get("cost_usd") or 0.0)
        worth = None if now is None else tokens * now
        positions.append(
            {
                "pool": pool,
                "token": p.get("token"),
                "name": names(pool),
                "opened_at": p.get("opened"),
                "entry_price": p.get("entry_price"),
                "price_now": now,
                "stop_price": p.get("stop_price"),
                "tps_hit": p.get("stage", 0),
                "cost_usd": round(cost, 2),
                "worth_usd": None if worth is None else round(worth, 2),
                # Reason: an estimate before selling costs; the bot books exits itself.
                "pnl_usd": None
                if worth is None
                else round(worth + float(p.get("realized_usd") or 0.0) - cost, 2),
                "wallets": len(p.get("wallets") or []),
                "liquidity_usd": (opened.get(pool) or {}).get("liquidity_usd"),
            }
        )
    trades = [
        {
            "pool": r.get("pool"),
            "token": r.get("token"),
            "name": names(str(r.get("pool"))),
            "opened_at": r.get("opened"),
            "closed_at": r.get("ts"),
            "pnl_usd": r.get("pnl_usd"),
            "pnl_pct": r.get("pnl_pct"),
            "reason": r.get("reason"),
            "tps_hit": r.get("stage", 0),
        }
        for r in reversed(closed[-TRADES_SHOWN:])
    ]
    return {
        "equity_usd": s.get("equity_usd"),
        "cash_usd": s.get("cash_usd"),
        "start_equity_usd": start_usd,
        "started_at": run_start or None,
        "updated_utc": s.get("updated_utc"),
        "closed_trades": s.get("closed_trades"),
        "win_rate": s.get("win_rate"),
        "net_pnl_usd": s.get("net_pnl_usd"),
        "smart_wallets": s.get("smart_wallets"),
        "scam_wallets": s.get("scam_wallets"),
        "skipped": sum(1 for r in rows if r.get("type") == "SKIPPED"),
        "equity": points,
        "positions": positions,
        "trades": trades,
    }
