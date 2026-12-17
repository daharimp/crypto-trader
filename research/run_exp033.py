"""EXP-2026-033: take-profits from chart levels, and locking gains in before TP1.

Owner, 2026-12-17: "the 3Rs should be based on technical analysis to lock in profits. We need
to secure gains before we let it all be lost". On Dec 16 the shorts reached about 1-1.5R and
the evening bounce took it all back: the ladder sits at 2R/4R/6R and the stop does not move
before TP1.

Exit rules compared (cells may be combined with ``+``):

* ``BASE``: the account's own config (main and degen 2R/4R/6R closing 25/25/50 with the stop
  to breakeven at TP1 and to TP1 at TP2; spot-perps has no ladder).
* ``SW``: the three take-profits sit just in front of chart levels instead of fixed R:
  confirmed 4h swing lows (for a short) or swing highs (for a long) from the last 180 days,
  a pivot being the extreme of 3 bars either side. Levels closer than ``min_r`` (1R) to the
  entry are skipped, levels within 0.5R of each other count once, and each target is placed
  0.1R before its level (price often turns just short of it). A missing level falls back to
  the previous target + 2R (2R/4R/6R when there is none). Same 25/25/50 split and stop moves.
* ``SW1``: only TP1 comes from the chart: the nearest level between 1R and 2.1R, placed
  0.1R in front of it (2R when there is none); TP2/TP3 stay at 4R/6R.
* ``SWW``: as ``SW`` but levels closer than 2R are skipped (keeps more of the big moves).
* ``BE<x>``: once the trade is ``x`` R in profit (on a bar's extreme) the stop moves to the
  entry price, fees covered. ``BE1`` = at 1R.
* ``LK<x>``: once the trade is ``x`` R in profit the stop moves to entry + (x - 1)R; e.g.
  ``LK1.5`` locks +0.5R at 1.5R.
* ``ST``: from 1R on, the stop trails behind the latest confirmed 4h swing high (short) or
  swing low (long) plus 0.1R, never worse than breakeven (structure trail).
* ``CH``: from 1R on, a chandelier trail 3 x ATR(14, 4h) behind the best price since entry,
  never worse than breakeven.

A stop only ever moves toward profit. If a bar reaches the trigger and then closes past the
moved stop, the trade exits at that close (the order of high and low is unknown). Every
trade keeps a stop. Same loop as EXP-2026-031 (real ``PaperPerpsAccount``, live configs v14/
v15 risk, live trend signal, decide at the close, fill at the next open), 12% of equity a
trade, no reversal flip, no AI step (LLM calls cannot be replayed).

Extra column ``gave_back``: trades that were at least 1R in profit at some point and still
closed at a net loss, as % of trades.

Usage: python research/run_exp033.py <data_dir> <cache_dir> <account> <window> <cell>[,...]
Past data, not a forecast.
"""

from __future__ import annotations

import bisect
import dataclasses
import json
import sys
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import exp023_lib as base
import exp024_lib as lib

from trader.perps.math import PerpSide
from trader.perps.params import PerpsParams, load_perps_params
from trader.perps.position import PerpPosition
from trader.perps.simulator import PaperPerpsAccount

D = Decimal
COINS = ("BTC", "ETH", "XRP", "SOL", "HYPE", "ZEC")
ACCOUNTS = {
    "main": ("jupiter.yaml", "4h", D(12)),
    "degen": ("jupiter-degen.yaml", "1h", D(12)),
    "spot-perps": ("jupiter-spot-perps.yaml", "4h", D(12)),
}
WINDOWS = {
    "dev": (datetime(2020, 10, 1, tzinfo=UTC), datetime(2024, 1, 1, tzinfo=UTC)),
    "hold": (datetime(2024, 1, 1, tzinfo=UTC), datetime(2026, 11, 24, tzinfo=UTC)),
}
H4 = timedelta(hours=4)
PIVOT_K = 3
LOOKBACK = timedelta(days=180)
DEFAULT_LADDER = ((D(2), D(25)), (D(4), D(25)), (D(6), D(50)))


@dataclasses.dataclass
class Levels:
    """Confirmed 4h pivots and ATR of one coin, by the time they are known."""

    times: list[datetime]  # confirmation time (close of the bar k bars after the pivot)
    highs: list[tuple[datetime, Decimal]]  # (confirmed at, level)
    lows: list[tuple[datetime, Decimal]]
    atr_t: list[datetime]  # close time of each 4h bar
    atr: list[Decimal]


def build_levels(bars: list[base.Row]) -> Levels:
    """Pivots (extreme of ``PIVOT_K`` bars either side) and ATR(14) of 4h candles."""
    highs, lows = [], []
    for i in range(PIVOT_K, len(bars) - PIVOT_K):
        win = bars[i - PIVOT_K : i + PIVOT_K + 1]
        known = bars[i + PIVOT_K][0] + H4
        if bars[i][2] == max(r[2] for r in win):
            highs.append((known, bars[i][2]))
        if bars[i][3] == min(r[3] for r in win):
            lows.append((known, bars[i][3]))
    atr_t, atr, trs = [], [], []
    for i in range(1, len(bars)):
        h, lo, pc = bars[i][2], bars[i][3], bars[i - 1][4]
        trs.append(max(h - lo, abs(h - pc), abs(lo - pc)))
        if len(trs) >= 14:
            atr_t.append(bars[i][0] + H4)
            atr.append(sum(trs[-14:], D(0)) / 14)
    return Levels([], highs, lows, atr_t, atr)


def _known(pivots: list[tuple[datetime, Decimal]], at: datetime) -> list[tuple[datetime, Decimal]]:
    i = bisect.bisect_right(pivots, (at, D("Infinity")))
    lo = bisect.bisect_left(pivots, (at - LOOKBACK, D("-Infinity")))
    return pivots[lo:i]


class ExitAccount(PaperPerpsAccount):
    """The paper account with chart-level take-profits and early stop moves (research)."""

    rules: set[str]
    be_at: Decimal | None
    lock_at: Decimal | None
    levels: dict[str, Levels]
    now_t: datetime
    stats: dict[str, int]

    def configure(self, rules: set[str], levels: dict[str, Levels]) -> None:
        self.rules, self.levels = rules, levels
        self.be_at = next((D(r[2:]) for r in rules if r.startswith("BE")), None)
        self.lock_at = next((D(r[2:]) for r in rules if r.startswith("LK")), None)
        self.stats = {"trades": 0, "reached_1r": 0, "gave_back": 0, "tp_levels": 0}
        self.tp: dict[str, list[Decimal]] = {}
        self.mfe: dict[str, Decimal] = {}
        self.best: dict[str, Decimal] = {}

    # --- opening: initial stop always known, chart targets fixed at entry
    def open(self, market, side, marks, now):  # type: ignore[no-untyped-def]
        d = super().open(market, side, marks, now)
        p = self.positions.get(market)
        if p is not None and p.opened_at == now:
            if p.initial_stop is None:
                p.initial_stop = self.stop_price(p)
            self.mfe[market], self.best[market] = D(0), p.entry_price
            self.stats["trades"] += 1
            if self.rules & {"SW", "SW1", "SWW"}:
                self.tp[market] = self._chart_targets(p)
        return d

    def _chart_targets(self, p: PerpPosition) -> list[Decimal]:
        assert p.initial_stop is not None
        r = abs(p.entry_price - p.initial_stop)
        lv = self.levels[p.market]
        long = p.side == PerpSide.LONG
        piv = _known(lv.highs if long else lv.lows, p.opened_at)
        sign = D(1) if long else D(-1)
        dist = sorted(
            {(lvl - p.entry_price) * sign / r for _, lvl in piv if (lvl - p.entry_price) * sign > 0}
        )
        min_r = D(2) if "SWW" in self.rules else D(1)
        if "SW1" in self.rules:
            first = next((x for x in dist if 1 <= x <= D("2.1")), None)
            self.stats["tp_levels"] += first is not None
            t1 = first - D("0.1") if first is not None else D(2)
            return [p.entry_price + sign * x * r for x in (t1, D(4), D(6))]
        picked: list[Decimal] = []
        for x in dist:
            if x < min_r:
                continue
            if picked and x - picked[-1] < D("0.5"):
                continue
            picked.append(x)
            if len(picked) == 3:
                break
        self.stats["tp_levels"] += len(picked)
        targets = [x - D("0.1") for x in picked]
        while len(targets) < 3:
            targets.append(targets[-1] + 2 if targets else D(2))
        return [p.entry_price + sign * x * r for x in targets]

    def tp_price(self, p: PerpPosition, step: int) -> Decimal | None:
        if p.market in self.tp and step < 3:
            return self.tp[p.market][step]
        return super().tp_price(p, step)

    # --- early stop moves before TP1, then the ladder
    def _take_profits(self, m, favorable, close, now):  # type: ignore[no-untyped-def]
        p = self.positions.get(m)
        if p is None or p.initial_stop is None:
            return super()._take_profits(m, favorable, close, now)
        sign = D(1) if p.side == PerpSide.LONG else D(-1)
        r = abs(p.entry_price - p.initial_stop)
        if (favorable - self.best[m]) * sign > 0:
            self.best[m] = favorable
        prog = (self.best[m] - p.entry_price) * sign / r
        self.mfe[m] = max(self.mfe[m], prog)
        fees = (self.params.open_fee_bps + self.params.close_fee_bps) / D(10_000)
        be = p.entry_price * (1 + sign * fees)
        cands: list[Decimal] = []
        if self.be_at is not None and prog >= self.be_at:
            cands.append(be)
        if self.lock_at is not None and prog >= self.lock_at:
            cands.append(p.entry_price + sign * (self.lock_at - 1) * r)
        if prog >= 1 and "ST" in self.rules:
            lv = self.levels[m]
            piv = _known(lv.lows if sign > 0 else lv.highs, now)
            if piv:
                cands.append(max(be * sign, (piv[-1][1] - sign * D("0.1") * r) * sign) * sign)
        if prog >= 1 and "CH" in self.rules:
            lv = self.levels[m]
            i = bisect.bisect_right(lv.atr_t, now) - 1
            if i >= 0:
                cands.append(max(be * sign, (self.best[m] - sign * 3 * lv.atr[i]) * sign) * sign)
        moved = False
        for c in cands:
            old = self.stop_price(p)
            if old is None or (c - old) * sign > 0:
                p.moved_stop, moved = c, True
        if self.params.take_profits is not None:
            super()._take_profits(m, favorable, close, now)
        p = self.positions.get(m)
        if p is not None and moved and close is not None:
            stop = self.stop_price(p)
            if stop is not None and (close - stop) * sign <= 0:
                self.close(m, {m: close}, now, reason="STOP_LOSS")
                self.stopped_today.add(m)

    def close(self, market, marks, now, reason, clock=None):  # type: ignore[no-untyped-def]
        p = self.positions.get(market)
        if p is not None and market in self.mfe:
            pnl = (marks[market] - p.entry_price) * (1 if p.side == PerpSide.LONG else -1)
            net = p.realized_usd + pnl / p.entry_price * p.size_usd
            if self.mfe[market] >= 1:
                self.stats["reached_1r"] += 1
                if net <= 0:
                    self.stats["gave_back"] += 1
            self.mfe.pop(market, None)
            self.tp.pop(market, None)
        return super().close(market, marks, now, reason, clock)


def run(
    params: PerpsParams,
    feed: lib.Feed,
    levels: dict[str, Levels],
    start: datetime,
    end: datetime,
    rules: set[str],
    pct: Decimal,
) -> base.Result:
    """The EXP-2026-031 loop without reversals, on ``ExitAccount``."""
    params = dataclasses.replace(
        params,
        markets={m: m for m in COINS},
        min_collateral_per_position_pct=None,
        max_collateral_per_position_pct=pct,
    )
    if rules & {"SW", "SW1", "SWW"} and params.take_profits is None:
        params = dataclasses.replace(params, take_profits=DEFAULT_LADDER)
    sig, mov, step = feed.signals(), feed.moves(), base.STEP[feed.tf]
    times = feed.times[bisect.bisect_left(feed.times, start) : bisect.bisect_left(feed.times, end)]
    acct = ExitAccount.start(params, times[0])
    acct.configure(rules, levels)
    last_time = {m: feed.order[m][-1] for m in COINS}
    last_close: dict[str, Decimal] = {}
    daily: dict[date, float] = {}
    peak, max_dd = acct.cash_usd, D(0)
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
            acct.apply_signal(m, sig[m].get(t), px, closes_at)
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
    st = acct.stats
    res.stats["reached_1r"] = st["reached_1r"] / max(st["trades"], 1) * 100
    res.stats["gave_back"] = st["gave_back"] / max(st["trades"], 1) * 100
    res.stats["chart_levels"] = st["tp_levels"] / max(st["trades"], 1)
    closed = [e for e in acct.events if e["event"] == "CLOSED"]
    res.stats["win_rate"] = (
        sum(1 for e in closed if D(e["pnl_usd"]) > 0) / max(len(closed), 1) * 100
    )
    return res


def main(data: Path, cache: Path, account: str, window: str, cells: list[str]) -> None:
    file, tf, pct = ACCOUNTS[account]
    params = load_perps_params(None, file)
    feed = lib.build_feed(data, tf, COINS, cache)
    levels = {m: build_levels(base.load(data, m, "4h")) for m in COINS}
    start, end = WINDOWS[window]
    for cell in cells:
        rules = set() if cell == "BASE" else set(cell.split("+"))
        res = run(params, feed, levels, start, end, rules, pct)
        out = {"account": account, "window": window, "cell": cell}
        out |= {k: round(float(v), 2) for k, v in res.stats.items()}
        print(json.dumps(out), flush=True)


if __name__ == "__main__":
    main(Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3], sys.argv[4], sys.argv[5].split(","))
