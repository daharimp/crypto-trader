"""EXP-2026-037: a coded "market turned" exit, re-entry only on a good setup (owner, 2026-12-17/18).

Owner, 2026-12-17 18:53 UTC: "dont go for the quick flip. when the trend flips like it did
today. exit and reposition in a good setup look at volume rsi and momentum". On 2026-12-18 the
architecture review found this exists only as wording in the AI's prompt (ADR-087), so the
owner asked for it in code: "resolve this".

Same loop as EXP-2026-031/036 (real ``PaperPerpsAccount``, live configs, decide at the close,
fill at the next open) on the live coins BTC, ETH and SOL. The turn uses the account's own
decision candles (4h on main and spot-perps, 1h on degen) and the same ``setup_check`` the AI
must pass (``trader.perps.ai_authority``: volume at or above its 20-bar average, RSI(14) 50-75
long or 25-50 short, MACD histogram on that side and moving that way).

Turn ``S<k>E<h>``: the setup against the trend side is "ok" on ``k`` bars in a row. The turn
stays on while the close is beyond the ``h``-bar EMA on the turn's side, and ends when it
crosses back or the trend rule comes round to the turn's side.

Modes while a turn is on:

* ``flat``: close the trend position and stay out (exit only);
* ``stage``: close it; open the turn side at ``rev_pct`` of equity (own stop and ladder; the
  live code uses the account's smallest size, so rev_pct 8 matches main and degen) only
  on a later bar whose setup for that side is "ok" again (no quick flip), then hold it while
  the turn lasts;
* ``flip``: close it and open the turn side at once (the quick flip, for comparison).

Usage: python research/run_exp037.py <data_dir> <cache_dir> <account> <window> <cell>[,...]
Cells: BASE, or <turn>-<mode>-<rev_pct>, e.g. S2E20-stage-8, S1E50-flat-0.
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
import run_exp031 as x31

from trader.perps.ai_authority import setup_check
from trader.perps.backtest import Bar
from trader.perps.math import PerpSide
from trader.perps.params import PerpsParams, load_perps_params
from trader.perps.simulator import PaperPerpsAccount

D = Decimal
COINS = ("BTC", "ETH", "SOL")
x31.COINS = COINS  # Reason: the 031 helpers read their module-level coin list.
WINDOWS = {
    **x31.WINDOWS,
    "recent": (datetime(2026, 11, 24, tzinfo=UTC), datetime(2026, 12, 18, tzinfo=UTC)),
}
LOOKBACK = 120  # bars handed to setup_check; the EMAs settle well inside this
Turn = tuple[PerpSide | None, bool]  # (turn side or None, setup for it "ok" on this bar)


def load_bars(data: Path, coin: str, tf: str) -> list[Bar]:
    """Read ``<coin>_<tf>.csv`` with its volume column, ascending."""
    bars: list[Bar] = []
    with open(data / f"{coin.lower()}_{tf}.csv", encoding="utf-8") as f:
        next(f)
        for line in f:
            ts, o, h, lo, c, v = line.strip().split(",")[:6]
            t = datetime.fromisoformat(ts.replace("Z", "+00:00"))
            bars.append(Bar(t, D(o), D(h), D(lo), D(c), D(v)))
    return bars


def _ema_last(xs: list[float], n: int) -> float:
    k, e = 2 / (n + 1), xs[0]
    for x in xs[1:]:
        e += k * (x - e)
    return e


def setups(bars: list[Bar]) -> dict[datetime, dict[str, str]]:
    """``setup_check`` per bar time, from the bars up to and including that bar."""
    return {
        b.open_time_utc: setup_check(bars[max(0, i - LOOKBACK + 1) : i + 1])
        for i, b in enumerate(bars)
    }


def turns(
    bars: list[Bar], trend: lib.Series, setup: dict[datetime, dict[str, str]], k: int, h: int
) -> dict[datetime, Turn]:
    """Turn state per bar time (module docstring)."""
    out: dict[datetime, Turn] = {}
    on: PerpSide | None = None
    streak = 0
    for i, b in enumerate(bars):
        t = b.open_time_utc
        side = trend.get(t)
        s = setup[t]
        if side is None:
            on, streak = None, 0
            out[t] = (None, False)
            continue
        against = PerpSide.LONG if side == PerpSide.SHORT else PerpSide.SHORT
        prev = on
        if on is not None and on != against:
            on = None  # the trend rule came round to the turn's side
        if on is not None:
            closes = [float(x.close) for x in bars[max(0, i - LOOKBACK + 1) : i + 1]]
            ema = _ema_last(closes, h)
            beyond = closes[-1] > ema if on == PerpSide.LONG else closes[-1] < ema
            if not beyond:
                on = None
        streak = streak + 1 if s[against.value] == "ok" else 0
        # Reason: as in trader.perps.turn_exit, a turn starts or restarts only after a fresh
        # run of k confirming bars, never on the bar a turn ended.
        if on is None and prev is None and streak >= k:
            on, streak = against, 0
        elif on is None and prev is not None:
            streak = 0
        out[t] = (on, on is not None and s[on.value] == "ok")
    return out


def run(
    params: PerpsParams,
    feed: lib.Feed,
    start: datetime,
    end: datetime,
    turn: dict[str, dict[datetime, Turn]] | None,
    mode: str,
    trend_pct: Decimal,
    rev_pct: Decimal,
) -> base.Result:
    """The EXP-2026-031 loop with the turn overlay (see ``run_exp031.run``)."""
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
    started: dict[str, datetime] = {}  # bar on which the current turn began, per coin
    stats = {"turn_exits": 0, "turn_opens": 0}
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
            target, on_turn = sig[m].get(t), False
            side, ok = turn[m].get(t, (None, False)) if turn is not None else (None, False)
            if side is None:
                started.pop(m, None)
            elif target is not None and side != target:
                started.setdefault(m, t)
                held = acct.positions.get(m)
                if mode == "flip":
                    target, on_turn = side, True
                elif mode == "stage" and (
                    (held is not None and held.side == side) or (ok and started[m] != t)
                ):
                    target, on_turn = side, True  # reposition on a later good setup, then hold
                else:
                    if held is not None and held.side != side:
                        stats["turn_exits"] += 1
                    target = None
            had = m in acct.positions
            acct.params = dataclasses.replace(
                params, max_collateral_per_position_pct=rev_pct if on_turn else trend_pct
            )
            acct.apply_signal(m, target, px, closes_at)
            acct.params = params
            if on_turn and not had and m in acct.positions:
                stats["turn_opens"] += 1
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
    res.stats.update(stats)
    return res


def main(data: Path, cache: Path, account: str, window: str, cells: list[str]) -> None:
    file, tf, trend_pct = x31.ACCOUNTS[account]
    params = load_perps_params(None, file)
    feed = lib.build_feed(data, tf, list(COINS), cache)
    start, end = WINDOWS[window]
    bars = {m: load_bars(data, m, tf) for m in COINS}
    setup = {m: setups(bars[m]) for m in COINS}
    sig = feed.signals()
    for cell in cells:
        if cell == "BASE":
            res = run(params, feed, start, end, None, "flat", trend_pct, D(0))
        else:
            rule, mode, rp = cell.split("-")
            k, h = (int(v) for v in rule[1:].split("E"))
            tv = {m: turns(bars[m], sig[m], setup[m], k, h) for m in COINS}
            res = run(params, feed, start, end, tv, mode, trend_pct, D(rp))
        out = {"account": account, "window": window, "cell": cell}
        out.update({k2: round(float(v), 2) for k2, v in res.stats.items()})
        print(json.dumps(out), flush=True)


if __name__ == "__main__":
    main(Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3], sys.argv[4], sys.argv[5].split(","))
