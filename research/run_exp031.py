"""EXP-2026-031: let a bot swing the other way on a reversal instead of waiting for 50/200.

Owner, 2026-12-16: "it shouldn't always stay short when an opportunity to adapt and swing the
opposite way appears; hedge small and do that if it makes sense". Today a coin changes side
only when the shared trend rule (ADR-044, 50/200 on 4h, 10/30 while ranging) flips.

A reversal trigger runs next to the trend rule on the same 4h closes, per coin, from data up
to the decision bar only:

* ``D<N>`` (breakout): against a downtrend, the close goes above the highest close of the
  previous N bars (against an uptrend, below the lowest). The reversal stays on until the
  close crosses back through the extreme of the previous N/2 bars the other way, or until
  the trend rule itself agrees with it (then it is an ordinary trend trade).
* ``X`` (fast cross): the 10/30 averages point against the trend rule.

What the bot does while a reversal is on (``mode``):

* ``flip``: close the trend position and hold the opposite side at ``rev_pct`` of equity
  (small), with the account's stop and ladder; back to the trend side when it ends.
* ``flat``: close the trend position and stay out (the "trim" proxy: same exit, no new bet).
* ``spare``: as ``flip``, but an open trend position is kept; the small opposite trade opens
  only on a coin that is flat (after a stop, the last take-profit, or the day's wait).

Trend trades post ``trend_pct`` of equity. Sizes are fixed here (no setup score) so the
cells differ only in the reversal rule. Same loop as EXP-2026-024 (``exp024_lib.run``):
real ``PaperPerpsAccount``, live configs, decide at the close, fill at the next open.

Usage: python research/run_exp031.py <data_dir> <cache_dir> <account> <window> <cell>[,...]
Cells: BASE, or <rule>-<mode>-<rev_pct>, e.g. D30-flip-6, X-flat-0.
Accounts: main (4h), degen (1h), spot-perps (4h). Windows: dev 2020-10..2024, hold
2024..2026-11-24. Past data, not a forecast.
"""

from __future__ import annotations

import bisect
import dataclasses
import json
import sys
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import exp023_lib as base
import exp024_lib as lib

from trader.perps.math import PerpSide
from trader.perps.params import PerpsParams, load_perps_params
from trader.perps.simulator import PaperPerpsAccount

D = Decimal
COINS = ("BTC", "ETH", "XRP", "SOL", "HYPE", "ZEC")  # live decision order (v14)
ACCOUNTS = {
    "main": ("jupiter.yaml", "4h", D(12)),
    "degen": ("jupiter-degen.yaml", "1h", D(12)),
    "spot-perps": ("jupiter-spot-perps.yaml", "4h", D(12)),
}
WINDOWS = {
    "dev": (datetime(2020, 10, 1, tzinfo=UTC), datetime(2024, 1, 1, tzinfo=UTC)),
    "hold": (datetime(2024, 1, 1, tzinfo=UTC), datetime(2026, 11, 24, tzinfo=UTC)),
}
Tagged = tuple[PerpSide | None, bool]  # (target side, is a reversal trade)


def _sma(closes: list[Decimal], n: int) -> Decimal | None:
    return sum(closes[-n:], D(0)) / n if len(closes) >= n else None


def reversal_factory(rule: str) -> Callable[[], Callable[[list[Decimal]], PerpSide | None]]:
    """A stateful per-coin reversal detector: the reversal side, or None when none is on."""

    def make() -> Callable[[list[Decimal]], PerpSide | None]:
        trend_fn = base.live_signal()
        state: dict[str, PerpSide | None] = {"on": None}

        def fn(closes: list[Decimal]) -> PerpSide | None:
            trend = trend_fn(closes)
            if trend is None:
                state["on"] = None
                return None
            against = PerpSide.LONG if trend == PerpSide.SHORT else PerpSide.SHORT
            if rule == "X":
                f, s = _sma(closes, 10), _sma(closes, 30)
                if f is None or s is None or f == s:
                    return None
                fast = PerpSide.LONG if f > s else PerpSide.SHORT
                return fast if fast == against else None
            n = int(rule[1:])
            if len(closes) <= n:
                return None
            prev, last = closes[-n - 1 : -1], closes[-1]
            half = closes[-n // 2 - 1 : -1]
            on = state["on"]
            if on is not None and on != against:
                on = None  # the trend rule turned and now agrees
            if on == PerpSide.LONG and last < min(half):
                on = None
            elif on == PerpSide.SHORT and last > max(half):
                on = None
            if on is None:
                if against == PerpSide.LONG and last > max(prev):
                    on = PerpSide.LONG
                elif against == PerpSide.SHORT and last < min(prev):
                    on = PerpSide.SHORT
            state["on"] = on
            return on

        return fn

    return make


def run(
    params: PerpsParams,
    feed: lib.Feed,
    start: datetime,
    end: datetime,
    rev: dict[str, lib.Series] | None,
    mode: str,
    trend_pct: Decimal,
    rev_pct: Decimal,
) -> base.Result:
    """The EXP-2026-024 loop with a reversal overlay (module docstring)."""
    params = dataclasses.replace(
        params, markets={m: m for m in COINS}, min_collateral_per_position_pct=None
    )
    sig, mov, step = feed.signals(), feed.moves(), base.STEP[feed.tf]
    times = feed.times[bisect.bisect_left(feed.times, start) : bisect.bisect_left(feed.times, end)]
    acct = PaperPerpsAccount.start(params, times[0])
    last_time = {m: feed.order[m][-1] for m in COINS}
    last_close: dict[str, Decimal] = {}
    daily: dict[date, float] = {}
    peak, max_dd = acct.cash_usd, D(0)
    is_rev: dict[str, bool] = {}
    rev_stats = {"opens": 0, "pnl": D(0)}
    for n, t in enumerate(times):
        closes_at = t + step
        row = {m: feed.rows[m][t] for m in COINS if t in feed.rows[m]}
        for m, r in row.items():
            last_close[m] = r[4]
        for m in [m for m in acct.positions if last_time[m] < t]:
            acct.close(m, last_close, closes_at, reason="DATA_ENDED")
        if n > 0:
            marks, favorable = dict(last_close), {}
            for m, p in acct.positions.items():
                if m in row:
                    long = p.side == PerpSide.LONG
                    marks[m] = row[m][3] if long else row[m][2]
                    favorable[m] = row[m][2] if long else row[m][3]
            acct.mark(
                marks,
                closes_at,
                opens={m: r[1] for m, r in row.items()},
                favorable=favorable,
                closes=dict(last_close),
            )
        px, tradable = dict(last_close), []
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
            target, reversal = sig[m].get(t), False
            r_side = rev[m].get(t) if rev is not None else None
            if r_side is not None and target is not None and r_side != target:
                reversal = True
                held = acct.positions.get(m)
                if mode == "spare" and held is not None and held.side == target:
                    target, reversal = held.side, False  # keep the trend position
                else:
                    target = r_side if mode in ("flip", "spare") else None
            had = m in acct.positions
            pct = rev_pct if reversal else trend_pct
            acct.params = dataclasses.replace(params, max_collateral_per_position_pct=pct)
            acct.apply_signal(m, target, px, closes_at)
            acct.params = params
            if not had and m in acct.positions:
                is_rev[m] = reversal
                rev_stats["opens"] += reversal
        acct.check_day_loss(px, closes_at) if tradable else None
        equity = acct.equity(px)
        peak = max(peak, equity)
        if peak > 0:
            max_dd = max(max_dd, (peak - equity) / peak * 100)
        daily[(closes_at - timedelta(seconds=1)).date()] = float(equity)
    final = times[-1] + step
    for m in list(acct.positions):
        acct.close(m, last_close, final, reason="END_OF_REPLAY")
    daily[(final - timedelta(seconds=1)).date()] = float(acct.cash_usd)
    res = base.Result(base.summarize(acct, daily, max_dd, start, end), acct.events, daily)
    res.stats["rev_opens"] = rev_stats["opens"]
    return res


def main(data: Path, cache: Path, account: str, window: str, cells: list[str]) -> None:
    file, tf, trend_pct = ACCOUNTS[account]
    params = load_perps_params(None, file)
    feed = lib.build_feed(data, tf, COINS, cache)
    start, end = WINDOWS[window]
    for cell in cells:
        if cell == "BASE":
            res = run(params, feed, start, end, None, "flip", trend_pct, D(0))
        else:
            rule, mode, rp = cell.split("-")
            rev = feed.signals(f"rev-{rule}", reversal_factory(rule))
            res = run(params, feed, start, end, rev, mode, trend_pct, D(rp))
        s = res.stats
        out = {
            "account": account,
            "window": window,
            "cell": cell,
            **{k: round(float(v), 2) for k, v in s.items()},
        }
        print(json.dumps(out), flush=True)


if __name__ == "__main__":
    main(Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3], sys.argv[4], sys.argv[5].split(","))
