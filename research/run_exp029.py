"""EXP-2026-029: closer take-profit ladders, re-entry after a winning exit, and rule
stand-ins for AI exits, on all four paper perps accounts (plan: EXP-2026-029-plan.md).

The loop is run_exp028.run (the EXP-2026-024 loop through the account's own
``apply_signal``) with three optional switches:

* ``ladder``: the take-profit ladder (R multiples and % of the opening size closed).
* ``reenter``: a coin whose position ended in profit (TP3, or the moved stop after a TP)
  may open again on the next bar instead of waiting for the next UTC day. A stop-loss
  before any TP still waits, as live.
* ``exit``: a stand-in for what the AI exit step is allowed to do, decided at the bar's
  close from data up to that close and filled at the next open like any signal change:
  ``G`` (give-back): once a position has been 2R or more in profit, close it when the
  close gives back half of the best open profit; ``F`` (fade): close a position that is
  1R or more in profit when the execution timeframe's own 10/30 average turns against it.

Usage: python research/run_exp029.py <data_dir> <cache_dir> <out_dir> <account> <window>
       <variant>[,<variant>...]
Accounts: main degen spot-perps top10. Windows: dev (2020-10-01..2024-01-01),
hold (2024-01-01..2026-11-25). Variant names: <ladder>[+RE][+G|+F], ladders below.
The balance is 100 times the configured $2,500, as in EXP-2026-023 to 028.
"""

from __future__ import annotations

import dataclasses
import json
import sys
from collections import deque
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import exp023_lib as base
import exp024_lib as lib

from trader.perps.math import PerpSide
from trader.perps.params import PerpsParams, load_perps_params
from trader.perps.simulator import PaperPerpsAccount

D = Decimal
LADDERS: dict[str, tuple[tuple[Decimal, Decimal], ...] | None] = {
    "NONE": None,  # spot-perps as configured today
    "L4812": ((D(4), D(25)), (D(8), D(25)), (D(12), D(50))),  # live today
    "L246": ((D(2), D(25)), (D(4), D(25)), (D(6), D(50))),
    "L1525": ((D("1.5"), D(30)), (D(3), D(30)), (D(5), D(40))),
    "L123": ((D(1), D(33)), (D(2), D(33)), (D(3), D(34))),
}
TOP10 = ("BTC", "ETH", "BNB", "XRP", "SOL", "TRX", "HYPE", "ZEC", "DOGE", "LINK")
ACCOUNTS = {
    # name: (config, execution timeframe, coins in decision order)
    "main": ("jupiter.yaml", "4h", base.COINS),
    "degen": ("jupiter-degen.yaml", "1h", base.COINS),
    "spot-perps": ("jupiter-spot-perps.yaml", "4h", base.COINS),
    "top10": ("top10.yaml", "1h", TOP10),
}
WINDOWS = {
    "dev": (datetime(2020, 10, 1, tzinfo=UTC), datetime(2024, 1, 1, tzinfo=UTC)),
    "hold": (datetime(2024, 1, 1, tzinfo=UTC), datetime(2026, 11, 25, tzinfo=UTC)),
}
SCALE = D(100)


class Account(PaperPerpsAccount):
    """The paper account, optionally letting a coin re-enter after a winning exit."""

    reenter: bool = False

    def mark(self, marks: dict[str, Decimal], now: datetime, **kw: Any) -> None:  # type: ignore[override]
        """As live; with ``reenter`` a position that hit a TP and then closed may reopen."""
        won = {m for m, p in self.positions.items() if p.tps_hit > 0}
        super().mark(marks, now, **kw)
        if self.reenter:
            for m in won - set(self.positions):
                self.stopped_today.discard(m)


def params_for(account: str, ladder: str, configs: Path | None) -> PerpsParams:
    """The account's live settings with another ladder, at ``SCALE`` times the balance."""
    file, _, coins = ACCOUNTS[account]
    p = load_perps_params(configs, file)
    return dataclasses.replace(
        p,
        markets={m: m for m in coins},
        starting_collateral_usd=p.starting_collateral_usd * SCALE,
        take_profits=LADDERS[ladder],
    )


def _sma(q: deque[Decimal], n: int) -> Decimal:
    return sum(list(q)[-n:], D(0)) / n


def run(
    params: PerpsParams,
    feed: lib.Feed,
    start: datetime,
    end: datetime,
    coins: tuple[str, ...],
    *,
    reenter: bool = False,
    exit_rule: str | None = None,
) -> base.Result:
    """run_exp028.run with the EXP-2026-029 switches (module docstring)."""
    import bisect

    sig, mov, step = feed.signals(), feed.moves(), base.STEP[feed.tf]
    times = feed.times[bisect.bisect_left(feed.times, start) : bisect.bisect_left(feed.times, end)]
    acct = Account.start(params, times[0])
    acct.reenter = reenter
    last_time = {m: feed.order[m][-1] for m in coins}
    last_close: dict[str, Decimal] = {}
    hist: dict[str, deque[Decimal]] = {m: deque(maxlen=30) for m in coins}
    best_r: dict[str, Decimal] = {}
    daily: dict[date, float] = {}
    peak, max_dd = acct.cash_usd, D(0)
    for n, t in enumerate(times):
        closes_at = t + step
        row = {m: feed.rows[m][t] for m in coins if t in feed.rows[m]}
        for m, r in row.items():
            last_close[m] = r[4]
            hist[m].append(r[4])
        for m in [m for m in acct.positions if last_time[m] < t]:
            acct.close(m, last_close, closes_at, reason="DATA_ENDED")
        if n > 0 and acct.positions:
            marks = dict(last_close)
            favorable = {}
            for m, p in acct.positions.items():
                if m in row:
                    is_long = p.side == PerpSide.LONG
                    marks[m] = row[m][3] if is_long else row[m][2]
                    favorable[m] = row[m][2] if is_long else row[m][3]
            acct.mark(
                marks,
                closes_at,
                opens={m: r[1] for m, r in row.items()},
                favorable=favorable,
                closes=dict(last_close),
            )
        elif n > 0:
            acct.mark(dict(last_close), closes_at)
        for m in list(best_r):
            if m not in acct.positions:
                del best_r[m]
        px = dict(last_close)
        tradable = []
        for m in row:
            nxt = feed.rows[m].get(closes_at)
            if nxt is not None and n < len(times) - 1:
                px[m] = nxt[1]
                tradable.append(m)
        for m in tradable:
            move = mov[m].get(t)
            if move is None:
                acct.daily_moves.pop(m, None)
            else:
                acct.daily_moves[m] = move
            target = sig[m].get(t)
            p = acct.positions.get(m)
            if exit_rule and p is not None and p.initial_stop is not None:
                sign = D(1) if p.side == PerpSide.LONG else D(-1)
                r_unit = abs(p.entry_price - p.initial_stop)
                ext = row[m][2] if p.side == PerpSide.LONG else row[m][3]
                best = max(best_r.get(m, D(0)), (ext - p.entry_price) * sign / r_unit)
                best_r[m] = best
                now_r = (row[m][4] - p.entry_price) * sign / r_unit
                out = False
                if exit_rule == "G":
                    out = best >= 2 and now_r <= best / 2
                elif exit_rule == "F" and now_r >= 1 and len(hist[m]) == 30:
                    fast_up = _sma(hist[m], 10) > _sma(hist[m], 30)
                    out = fast_up != (p.side == PerpSide.LONG)
                if out:
                    acct.close(m, px, closes_at, reason="AI_EXIT")
                    best_r.pop(m, None)
                    # Reason: an exit in profit is a winning exit; the coin waits for the
                    # next signal change or day like a TP3 unless re-entry is on.
                    if not reenter:
                        acct.stopped_today.add(m)
            acct.confidence = {}
            acct.apply_signal(m, target, px, closes_at)
        if tradable:
            acct.check_day_loss(px, closes_at)
        equity = acct.equity(px)
        peak = max(peak, equity)
        if peak > 0:
            max_dd = max(max_dd, (peak - equity) / peak * 100)
        daily[(closes_at - timedelta(seconds=1)).date()] = float(equity)
    final = times[-1] + step
    for m in list(acct.positions):
        acct.close(m, last_close, final, reason="END_OF_REPLAY")
    daily[(final - timedelta(seconds=1)).date()] = float(acct.cash_usd)
    return base.Result(base.summarize(acct, daily, max_dd, start, end), acct.events, daily)


def trades(events: list[dict[str, Any]]) -> list[float]:
    """Net result of every whole trade (open fee, partial closes, final close)."""
    open_: dict[str, float] = {}
    out: list[float] = []
    for e in events:
        m = e.get("market")
        if e["event"] == "OPENED":
            open_[m] = -float(e["fee_usd"])
        elif e["event"] == "TAKE_PROFIT" and m in open_:
            open_[m] += float(e["pnl_usd"]) - float(e["fees_usd"])
        elif e["event"] == "CLOSED" and m in open_:
            out.append(open_.pop(m) + float(e["pnl_usd"]) - float(e["fees_usd"]))
    return out


def main() -> None:
    data, cache, out, account, window, variants = sys.argv[1:7]
    _, tf, coins = ACCOUNTS[account]
    start, end = WINDOWS[window]
    feed = lib.build_feed(Path(data), tf, list(coins), Path(cache))
    out_dir = Path(out)
    out_dir.mkdir(parents=True, exist_ok=True)
    for v in variants.split(","):
        parts = v.split("+")
        p = params_for(account, parts[0], None)
        reenter = "RE" in parts
        exit_rule = next((x for x in parts[1:] if x in ("G", "F")), None)
        res = run(p, feed, start, end, tuple(coins), reenter=reenter, exit_rule=exit_rule)
        t = trades(res.events)
        s = dict(res.stats)
        s["win_rate"] = sum(1 for x in t if x > 0) / max(len(t), 1) * 100
        s["closed_trades"] = len(t)
        s["ai_exits"] = sum(
            1 for e in res.events if e["event"] == "CLOSED" and e["reason"] == "AI_EXIT"
        )
        name = f"{account}-{window}-{v}"
        (out_dir / f"{name}.json").write_text(json.dumps(s), encoding="utf-8")
        print(
            f"{account:10} {window:4} {v:14} | {s['cagr']:7.1f}%/yr | Sharpe {s['sharpe']:5.2f} "
            f"| DD {s['dd']:4.1f}% | {s['trades_mo']:5.1f} trades/mo | win {s['win_rate']:4.1f}% "
            f"| TP fills {s['tp_fills']} | AI exits {s['ai_exits']}",
            flush=True,
        )


if __name__ == "__main__":
    main()
