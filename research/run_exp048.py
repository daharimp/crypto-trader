"""EXP-2026-048: does closing a trade on two or more warning flags help? (daily review, 2026-12-29)

On 2026-12-29 main and degen ran their first day on full AI authority. The AI closed four trades
and banked part of one four times; seven of the eight calls gave two warning flags as the reason
(``trader.perps.position_check``: momentum no longer with the trade; volume against it at least 1.5x
the volume with it; a confirmed setup the other way; the setup it opened on no longer holds). The
prompt says "several flags together ... mean the trade is invalidated: close it (or bank and
tighten)". That habit was never replayed. This runs it as a rule on the live main and degen
settings. The AI also reads news, levels and its own record, so this tests the habit, not the AI.

Cells (each acts at a bar's close, fills at the next open; a closed coin waits for the next UTC
day, then the trend rule may open it again. Live, a full-authority AI may also reopen it the same
day on a good setup, so the CLOSE cells can overstate the cost):

* ``CLOSE2`` / ``CLOSE3``: close when at least 2 / 3 flags are up.
* ``CLOSE2P``: as CLOSE2, only while the trade is ahead.
* ``HALF2``: at 2 or more flags bank half of what is left, at most twice a trade.
* ``HALF2P``: as HALF2, only while the trade is ahead, which is all the live bot allows. Added
  after the first results, on the independent reviewer's finding, so a pass would be weaker evidence.
* ``<cell>@<days>``: the same with the flags moved in time (wrapped inside the window): the same
  habit at the wrong moments.

PASS RULE (written before any run; per account). A cell passes only if all hold against BASE:
1. Sharpe is higher in dev and in hold; 2. max drawdown is at most 2 points deeper in both;
3. ``recent`` does not end lower; 4. its mean Sharpe gain over dev and hold beats at least 9 of
10 time-shifted copies. "hold" was used by 20+ earlier experiments, so it is not a clean test.

SECOND READING (also fixed before the runs; the first main run divided by the moved stop instead
of the first one, which is corrected here and does not touch the cells): over every bar a BASE
trade is held, the move in the trade's favour over the next 24 hours, in R, by the number of
flags up. If two flags mean the trade is invalidated, the average after them should be below zero and below the rest.

Not modelled: as in ``replay_bot.py``. Volumes are Binance's, not Kraken's. Past data, not a forecast.

Usage: uv run python research/run_exp048.py <main|degen> [--shifts 10] [--data data/history]
"""

from __future__ import annotations

import argparse
import multiprocessing
import sys
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import exp023_lib as base
import exp024_lib as lib
import numpy as np
import replay_bot
import run_exp037 as x37
import run_exp039 as x39

from trader.perps.math import PerpSide, pnl_usd
from trader.perps.position_check import LOOKBACK_BARS, PRESSURE_BARS, position_check

CELLS = ("CLOSE2", "CLOSE3", "CLOSE2P", "HALF2", "HALF2P")
SIDES = (PerpSide.LONG, PerpSide.SHORT)
# Per bar open time and side: flags that need no entry memory, and whether that side's setup is ok.
Flags = dict[datetime, dict[PerpSide, tuple[int, bool]]]


def flag_table(data: Path, coin: str, tf: str) -> Flags:
    """The live ``position_check`` at every bar, for both sides."""
    bars = x37.load_bars(data, coin, tf)
    out: Flags = {}
    for i in range(max(LOOKBACK_BARS, PRESSURE_BARS), len(bars)):
        seen = bars[i - LOOKBACK_BARS + 1 : i + 1]
        checks = {s: position_check(s, seen, None) for s in SIDES}
        out[bars[i].open_time_utc] = {
            s: (len(c["flags"]), c["now"]["with_trade"] == "ok") for s, c in checks.items()
        }
    return out


def shifted(table: Flags, start: datetime, end: datetime, days: int) -> Flags:
    """The table moved ``days`` later inside ``[start, end)``, wrapped around."""
    times = [t for t in table if start <= t < end]
    k = sum(t < start + timedelta(days=days) for t in times)
    return dict(zip(times, [table[t] for t in times[-k:] + times[:-k]], strict=True))


class FlagAccount(x39.ScoredAccount):
    """The paper account that acts on the flags (research)."""

    cell: str
    flags: dict[str, Flags]
    held_bars: list[tuple[str, datetime, int, PerpSide, float]]
    acts: int

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.entry_ok: dict[str, tuple[datetime, bool]] = {}
        # Reason: R is the first stop's distance; a stop moved to entry would make it near zero.
        self.first_risk: dict[str, float] = {}

    def count(self, market: str, bar: datetime) -> int:
        """Flags up on an open trade at this bar, the entry-setup one included."""
        p = self.positions[market]
        n, ok = self.flags[market].get(bar, {}).get(p.side, (0, True))
        opened, was_ok = self.entry_ok.get(market, (None, False))
        return n + (opened == p.opened_at and was_ok and not ok)

    def apply_signal(self, market, target, marks, now, decided_at=None):  # type: ignore[no-untyped-def]
        """Act on the flags of a trade the rule keeps, then follow the rule."""
        bar = now - self.step
        p = self.positions.get(market)
        if p is not None and p.side == target:
            n = self.count(market, bar)
            r = self.first_risk.get(market, 0.0)
            type(self).held_bars.append((market, now, n, p.side, r))
            ahead = pnl_usd(p.side, p.size_usd, p.entry_price, marks[market]) > 0
            need = 3 if self.cell == "CLOSE3" else 2
            if self.cell.startswith("CLOSE") and n >= need and (ahead or self.cell != "CLOSE2P"):
                self.close(market, marks, now, reason="AI_EXIT")
                self.stopped_today.add(market)
                type(self).acts += 1
            elif (
                self.cell in ("HALF2", "HALF2P")
                and n >= 2
                and p.ai_banks < 2
                and (ahead or self.cell == "HALF2")
            ):
                self._close_part(market, Decimal("0.5"), marks[market], now, "AI")
                if market in self.positions:
                    self.positions[market].ai_banks += 1
                type(self).acts += 1
        super().apply_signal(market, target, marks, now, decided_at)
        q = self.positions.get(market)
        if q is not None and q.opened_at == now:
            ok = self.flags[market].get(bar, {}).get(q.side, (0, False))[1]
            self.entry_ok[market] = (now, ok)
            stop = self.stop_price(q)
            self.first_risk[market] = 0.0 if stop is None else float(abs(stop / q.entry_price - 1))


_REP: replay_bot.Replayer | None = None
_FLAGS: dict[str, Flags] = {}


def job(args: tuple[str, str, int]) -> tuple[dict[str, float], list[Any]]:
    """Replay one cell over one window; its stats and, for BASE, the bars it held."""
    cell, window, days = args
    rep = _REP
    assert rep is not None
    start, end = rep.windows[window]
    acct = FlagAccount
    acct.cell, acct.held_bars, acct.acts = cell, [], 0
    acct.flags = {m: shifted(f, start, end, days) if days else f for m, f in _FLAGS.items()}
    sig = rep.sig[(params := replay_bot.changed(rep.cfg, {})).trend_read]
    acct.parts, acct.sig, acct.floor = rep.parts, sig, 0.0
    acct.step = base.STEP[rep.feed.tf]
    lib.PaperPerpsAccount = acct  # type: ignore[misc]
    stats = dict(lib.run(params, rep.feed, start, end, signals=sig).stats)
    stats["acts"] = acct.acts
    return stats, acct.held_bars if cell == "BASE" else []


def after_flags(rep: replay_bot.Replayer, held: list[Any]) -> str:
    """Mean move over the next 24 hours in R by flag count; the error clusters by UTC day."""
    rows: dict[str, dict[Any, list[float]]] = defaultdict(lambda: defaultdict(list))
    for m, now, n, side, r in held:
        then = rep.feed.rows[m].get(now + timedelta(hours=24))
        if then is None or r <= 0:
            continue
        px = float(rep.feed.rows[m][now][1])
        move = (float(then[1]) / px - 1) / r * (1 if side == PerpSide.LONG else -1)
        for key in {str(min(n, 3)) + (" or more" if n >= 3 else ""), "0-1" if n < 2 else "2+"}:
            rows[key][now.date()].append(move)
    out = []
    for key in sorted(rows):
        days = rows[key]
        total = sum(len(v) for v in days.values())
        mean = sum(sum(v) for v in days.values()) / total
        # Reason: bars of one day share one market move, so days are the independent unit.
        se = np.sqrt(sum((sum(v) - mean * len(v)) ** 2 for v in days.values())) / total
        out.append(f"  flags {key:<10} bars {total:>6}  next 24h {mean:+.3f}R (se {se:.3f})")
    return "\n".join(out)


def main(argv: list[str]) -> int:
    """Run every cell and its shifted copies, then print the table and the verdicts."""
    p = argparse.ArgumentParser()
    p.add_argument("account", choices=("main", "degen"))
    p.add_argument("--data", type=Path, default=Path("data/history"))
    p.add_argument("--shifts", type=int, default=10)
    p.add_argument("--jobs", type=int, default=4)
    a = p.parse_args(argv)
    global _REP
    _REP = rep = replay_bot.Replayer(a.account, a.data, None)
    fork = multiprocessing.get_context("fork")
    with ProcessPoolExecutor(a.jobs, mp_context=fork) as pool:
        tables = pool.map(
            flag_table, [a.data] * len(rep.coins), rep.coins, [rep.feed.tf] * len(rep.coins)
        )
        _FLAGS.update(zip(rep.coins, tables, strict=True))
    todo = [(c, w, 0) for c in ("BASE", *CELLS) for w in rep.windows]
    for c in CELLS:
        for w in ("dev", "hold"):
            span = (rep.windows[w][1] - rep.windows[w][0]).days
            todo += [(c, w, span * (i + 1) // (a.shifts + 1)) for i in range(a.shifts)]
    with ProcessPoolExecutor(a.jobs, mp_context=fork) as pool:
        done = list(pool.map(job, todo))
    by: dict[tuple[str, str], list[dict[str, float]]] = defaultdict(list)
    print(
        f"{a.account} config v{rep.cfg.version}, coins {','.join(rep.coins)}, to {rep.end:%Y-%m-%d %H:%M}"
    )
    print(
        f"{'cell':<9}{'window':<8}{'%/yr':>8}{'Sharpe':>8}{'max DD':>8}{'trades':>8}{'acts':>7}{'end $':>9}"
    )
    for (c, w, days), (s, held) in zip(todo, done, strict=True):
        by[c, w].append(s)
        if days:
            continue
        print(
            f"{c:<9}{w:<8}{s['cagr']:>8.1f}{s['sharpe']:>8.2f}{s['dd']:>8.1f}{s['trades']:>8.0f}"
            f"{s['acts']:>7.0f}{s['end']:>9.0f}"
        )
        if held:
            print(after_flags(rep, held))
    for c in CELLS:
        gain = [
            sum(by[c, w][i]["sharpe"] - by["BASE", w][0]["sharpe"] for w in ("dev", "hold")) / 2
            for i in range(a.shifts + 1)
        ]
        beaten = sum(gain[0] > g for g in gain[1:])
        now = {w: by["BASE", w][0] for w in rep.windows}
        why = replay_bot.Rule().failures(now, {w: by[c, w][0] for w in rep.windows})
        if beaten < 0.9 * a.shifts:
            why.append("no better than the shifted copies")
        print(
            f"{c}: mean Sharpe gain {gain[0]:+.2f}, beats {beaten} of {a.shifts} shifted copies "
            f"(their mean {np.mean(gain[1:]):+.2f}): {'FAIL (' + ', '.join(why) + ')' if why else 'PASS'}"
        )
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
