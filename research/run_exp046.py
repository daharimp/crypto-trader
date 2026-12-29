"""EXP-2026-046: does checking more often than every 4 hours catch better trades?

Owner, 2026-12-29 01:24 UTC: "why is this so spread out we're missing trades by having a 4 hour
gap"; 01:24 UTC: "how frequently can this occur?"

Every cell of a table runs on the SAME fine candles (15m or 5m), so stops and take-profits are
checked equally often everywhere and only the moment a trade may be decided differs.

* ``C4`` (control): the side changes only when a 4h candle closes, as main and degen do now.
* ``F60``/``F15``/``F5``: the same 4h rule re-read every 60/15/5 minutes with the latest price
  standing in for the unfinished 4h candle.
* ``N60``/``N15``/``N5``: the same rule computed on that timeframe's own candles (50/200 bars of
  1h, 15m or 5m), i.e. a truly faster trader.
* ``W60``/``W15``/``W5``: constant watching. Between 4h closes the side may change early only if
  the re-read rule has turned AND ``setup_check`` (volume, RSI, momentum; ADR-087) confirms the
  new side on completed 60/15/5m candles. The next 4h close decides again.
* ``R60``/``R15``/``R5``: 4h sides, but a coin that stopped out (or finished its ladder) does not
  wait for the next UTC day: it re-enters the trend side at the first later 60/15/5m close whose
  ``setup_check`` confirms it.
* ``R240``: as above at the next 4h close, with no setup needed.
* ``WR15``/``WR5``: W and R together.

PASS RULE (written before any run; per account, each cell against ``C4`` on the same candles):
1. Sharpe higher in dev and in hold;
2. max drawdown at most 2 points deeper in dev and in hold;
3. the window ``recent`` (Nov 24 - Dec 27 2026) does not end lower;
4. in a paired 20-day block bootstrap of dev and hold daily returns, the mean Sharpe gain is above
   zero in at least 95% of 2,000 resamples.
About 1 cell in 20 passes step 4 by luck. "hold" was used by 20+ experiments: a second check only.

Loop: ``exp024_lib.run`` with the real ``PaperPerpsAccount``, live configs and score sizing as in
EXP-2026-039/045. Fill = next fine candle's open (no AI delay, no slippage: this flatters the
fast cells). Not modelled: AI step, chart TP1 (2R instead), slow 30-day flip, funding.

Usage: python research/run_exp046.py run <data_dir> <out_dir> <account> <window> <5m|15m> <cells>
       python research/run_exp046.py table <out_dir>
       python research/run_exp046.py wait <data_dir>
"""

from __future__ import annotations

import bisect
import json
import sys
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import exp023_lib as base
import exp024_lib as lib
import numpy as np
import run_exp039 as x39

from trader.perps.math import PerpSide, typical_daily_move
from trader.perps.params import load_perps_params

COINS = x39.COINS
MIN = {"5m": 5, "15m": 15, "1h": 60, "4h": 240}
base.STEP.update({"5m": timedelta(minutes=5), "15m": timedelta(minutes=15)})
WINDOWS = {
    "dev": x39.WINDOWS["dev"],
    "hold": x39.WINDOWS["hold"],
    "recent": (datetime(2026, 11, 24, tzinfo=UTC), datetime(2026, 12, 28, tzinfo=UTC)),
}
SIDE = {1: PerpSide.LONG, -1: PerpSide.SHORT, 0: None}


def arrays(data: Path, coin: str, tf: str) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Close times (unix seconds), closes and volumes of one candle file."""
    ts, c, v = [], [], []
    with open(data / f"{coin.lower()}_{tf}.csv", encoding="utf-8") as f:
        next(f)
        for line in f:
            p = line.split(",")
            ts.append(datetime.fromisoformat(p[0].replace("Z", "+00:00")).timestamp())
            c.append(float(p[4]))
            v.append(float(p[5]))
    return np.array(ts) + MIN[tf] * 60, np.array(c), np.array(v)


def sides(done: np.ndarray, idx: np.ndarray, latest: np.ndarray | None) -> np.ndarray:
    """
    The live rule (50/200, or 10/30 while the 30-day efficiency is under 0.05) per reading.

    ``done`` are completed closes, ``idx`` the last completed one at each reading. ``latest`` is
    the price appended as the unfinished candle's close, or None to read completed closes only.
    """
    total = np.concatenate([[0.0], np.cumsum(done)])
    path = np.concatenate([[0.0], np.cumsum(np.abs(np.diff(done)))])
    ok = idx >= 200
    i = np.where(ok, idx, 200)
    extra = 0 if latest is None else 1
    x = np.zeros(len(i)) if latest is None else latest

    def avg(n: int) -> np.ndarray:
        return (total[i + 1] - total[i + 1 - (n - extra)] + x) / n

    if latest is None:
        net, way = np.abs(done[i] - done[i - 180]), path[i] - path[i - 180]
    else:
        net = np.abs(x - done[i - 179])
        way = path[i] - path[i - 179] + np.abs(x - done[i])
    ranging = net < 0.05 * way
    out = np.where(ranging, np.sign(avg(10) - avg(30)), np.sign(avg(50) - avg(200)))
    return np.where(ok, out, 0).astype(int)


def _ema(x: np.ndarray, n: int) -> np.ndarray:
    k, out = 2 / (n + 1), np.empty(len(x))
    out[0] = x[0]
    for j in range(1, len(x)):
        out[j] = out[j - 1] + k * (x[j] - out[j - 1])
    return out


def setups(c: np.ndarray, v: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """``ai_authority.setup_check`` per completed candle: (long ok, short ok)."""
    n = len(c)
    tv = np.concatenate([[0.0], np.cumsum(v)])
    vol = np.zeros(n, bool)
    vol[20:] = v[20:] * 20 >= tv[20:n] - tv[: n - 20]
    d = np.concatenate([[0.0], np.diff(c)])
    up, dn = np.cumsum(np.maximum(d, 0)), np.cumsum(np.maximum(-d, 0))
    g, lo = np.zeros(n), np.zeros(n)
    g[14:], lo[14:] = up[14:] - up[:-14], dn[14:] - dn[:-14]
    rsi = 100 * g / np.maximum(g + lo, 1e-12)
    macd = _ema(c, 12) - _ema(c, 26)
    h = macd - _ema(macd, 9)
    dh = np.concatenate([[0.0], np.diff(h)])
    ready = np.arange(n) >= 40
    return (
        ready & vol & (rsi >= 50) & (rsi <= 75) & (h > 0) & (dh > 0),
        ready & vol & (rsi >= 25) & (rsi <= 50) & (h < 0) & (dh < 0),
    )


class View:
    """Everything one coin's cells read, on the grid of fine candle close times ``at``."""

    def __init__(self, data: Path, coin: str, grid: str) -> None:
        """Load the candles and the closed and re-read sides."""
        self.data, self.coin = data, coin
        self.at, self.px, _ = arrays(data, coin, grid)
        self.t4, self.c4, _ = arrays(data, coin, "4h")
        self.i4 = np.searchsorted(self.t4, self.at, side="right") - 1
        self.closed = sides(self.c4, self.i4, None)
        re = sides(self.c4, self.i4, self.px)
        self.boundary = self.at % 14400 == 0
        self.reread = np.where(self.boundary, self.closed, re)

    def setup(self, every: int) -> np.ndarray:
        """At closes of ``every``-minute candles: +1/-1/2 side(s) confirmed, else 0."""
        tf = {60: "1h", 15: "15m", 5: "5m"}[every]
        t, c, v = arrays(self.data, self.coin, tf)
        long, short = setups(c, v)
        j = np.searchsorted(t, self.at)
        hit = (j < len(t)) & (t[np.minimum(j, len(t) - 1)] == self.at)
        j = np.minimum(j, len(t) - 1)
        return np.where(hit & long[j], 1, np.where(hit & short[j], -1, 0))

    def side(self, cell: str) -> np.ndarray:
        """The side a cell wants at each fine close."""
        kind, every = cell[0], int(cell.lstrip("CFNWR"))
        if kind in "CR":
            return self.closed
        if cell.startswith("WR"):
            kind = "W"
        if kind == "N":
            tf = {60: "1h", 15: "15m", 5: "5m"}[every]
            t, c, _ = arrays(self.data, self.coin, tf)
            return sides(c, np.searchsorted(t, self.at, side="right") - 1, None)
        look = (self.at % (every * 60) == 0) | self.boundary
        if kind == "W":
            look = self.boundary | (look & (self.setup(every) == self.reread))
        # Reason: hold the side read at the last look until the next one.
        last = np.maximum.accumulate(np.where(look, np.arange(len(look)), 0))
        return self.reread[last]


class TimedAccount(x39.ScoredAccount):
    """Score sizing on any grid, and the early re-entry after a stop (research)."""

    again: dict[str, dict[datetime, int]] | None = None

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.out_since: dict[str, datetime] = {}

    def score(self, market: str, side: PerpSide, now: datetime) -> float:
        """The ADR-054 composite from candles closed by ``now`` (any minute)."""
        votes = [self.sig[o].get(now - self.step) for o in COINS if o != market]
        at = now.replace(hour=now.hour // 4 * 4, minute=0)
        while at not in self.parts[market]:
            at -= x39.H4
        strength, *views = self.parts[market][at]
        long = side == PerpSide.LONG
        agree = sum(0.5 if v is None else float(bool(v) == long) for v in views) / 2
        return (sum(v == side for v in votes) / len(votes) + strength + agree) / 3

    def apply_signal(self, market, target, marks, now, decided_at=None):  # type: ignore[no-untyped-def]
        """Follow the side; under R cells a stopped coin may re-enter on a confirmed setup."""
        if market not in self.stopped_today:
            self.out_since.pop(market, None)
        elif self.again is not None and target is not None:
            since = self.out_since.setdefault(market, now)
            want = 1 if target == PerpSide.LONG else -1
            if now > since and self.again[market].get(now) in (want, 2):
                self.stopped_today.discard(market)
        super().apply_signal(market, target, marks, now, decided_at)


def feed_for(data: Path, grid: str, start: datetime, end: datetime) -> lib.Feed:
    """Fine candles of the window, with the daily move known at the last completed 4h close."""
    rows = {}
    for m in COINS:
        keep = [r for r in base.load(data, m, grid) if start <= r[0] < end]
        rows[m] = {r[0]: r for r in keep}
    order = {m: list(rows[m]) for m in COINS}
    times = sorted(set().union(*order.values()))
    feed = lib.Feed(grid, COINS, times, rows, order, None)
    step = base.STEP[grid]
    for m in COINS:
        r4 = base.load(data, m, "4h")
        ends, closes = [r[0] + x39.H4 for r in r4], [r[4] for r in r4]
        known: dict[int, Decimal | None] = {}
        out = {}
        for t in order[m]:
            i = bisect.bisect_right(ends, t + step) - 1
            if i not in known:
                known[i] = typical_daily_move(closes[max(0, i - 199) : i + 1], 6)
            out[t] = known[i]
        feed._mem["moves", m] = out
    return feed


def run(data: Path, out: Path, account: str, window: str, grid: str, cells: list[str]) -> None:
    """Replay each cell; save its stats and daily equity."""
    params = load_perps_params(None, x39.ACCOUNTS[account][0])
    start, end = WINDOWS[window]
    feed = feed_for(data, grid, start, end)
    views = {m: View(data, m, grid) for m in COINS}
    step = base.STEP[grid]
    when = {m: [datetime.fromtimestamp(s, UTC) for s in views[m].at] for m in COINS}
    cls = TimedAccount
    cls.parts = {m: x39.score_parts(data, m) for m in COINS}
    cls.step, cls.floor = step, 0.0
    lib.PaperPerpsAccount = cls  # type: ignore[misc]
    out.mkdir(parents=True, exist_ok=True)
    for cell in cells:
        sig = {
            m: {t - step: SIDE[int(s)] for t, s in zip(when[m], views[m].side(cell), strict=True)}
            for m in COINS
        }
        cls.sig, cls.again = sig, None
        if "R" in cell:
            every = int(cell.lstrip("WR"))
            cls.again = {
                m: dict(
                    zip(
                        when[m],
                        np.where(views[m].boundary, 2, 0).tolist()
                        if every == 240
                        else views[m].setup(every).tolist(),
                        strict=True,
                    )
                )
                for m in COINS
            }
        res = lib.run(params, feed, start, end, signals=sig)
        s = res.stats
        gross = sum(float(e["pnl_usd"]) for e in res.events if "pnl_usd" in e)
        row = {"account": account, "window": window, "grid": grid, "cell": cell}
        row |= {k: round(v, 3) for k, v in s.items()}
        row["gross"], row["daily"] = gross, {str(d): v for d, v in sorted(res.daily_equity.items())}
        name = f"{account}-{window}-{grid}-{cell}.json"
        (out / name).write_text(json.dumps(row), encoding="utf-8")
        print(account, window, grid, cell, base.cell(s), flush=True)


def gain(pairs: list[tuple[np.ndarray, np.ndarray]]) -> float:
    """Share of paired 20-day block resamples where the mean Sharpe gain is above zero."""
    rng, wins = np.random.default_rng(46), 0
    for _ in range(2000):
        diff = 0.0
        for a, b in pairs:
            starts = rng.integers(0, len(a) - 20, len(a) // 20)
            ix = (starts[:, None] + np.arange(20)).ravel()
            diff += b[ix].mean() / b[ix].std() - a[ix].mean() / a[ix].std()
        wins += diff > 0
    return wins / 2000


def table(out: Path) -> None:
    """Print every cell against its control and the pass rule."""
    rows = {}
    for p in sorted(out.glob("*.json")):
        r = json.loads(p.read_text(encoding="utf-8"))
        eq = np.array([10000.0, *r["daily"].values()])
        r["rets"] = np.diff(eq) / eq[:-1]
        rows[r["account"], r["grid"], r["cell"], r["window"]] = r
    for account, grid, cell in sorted({k[:3] for k in rows}):
        r = {w: rows.get((account, grid, cell, w)) for w in WINDOWS}
        c = {w: rows.get((account, grid, "C4", w)) for w in WINDOWS}
        text = f"{account:10} {grid:3} {cell:5}"
        for w in ("dev", "hold"):
            text += f" | {w} " + (base.cell(r[w]) if r[w] else "-")
        text += f" | recent {r['recent']['end']:7.0f}" if r["recent"] else ""
        if cell != "C4" and all(r.values()) and all(c.values()):
            two = ("dev", "hold")
            p = gain([(c[w]["rets"], r[w]["rets"]) for w in two])
            checks = [
                all(r[w]["sharpe"] > c[w]["sharpe"] for w in two),
                all(r[w]["dd"] <= c[w]["dd"] + 2 for w in two),
                r["recent"]["end"] >= c["recent"]["end"],
                p >= 0.95,
            ]
            text += f" | p {p:.2f} {''.join('Y' if x else 'n' for x in checks)}"
            text += " PASS" if all(checks) else ""
        print(text)


def wait(data: Path) -> None:
    """What waiting for the 4h close costs: early turns, how many vanish, and the price moved."""
    for m in COINS:
        v = View(data, m, "5m")
        a = int(np.searchsorted(v.at, WINDOWS["dev"][0].timestamp()))
        ends = [i for i in np.flatnonzero(v.boundary) if i > a and i >= 48]
        real, false, moved, early = 0, 0, [], []
        for e in ends:
            if v.at[e] - v.at[e - 48] != 14400:
                continue
            old, new = v.closed[e - 1], v.closed[e]
            inside = np.flatnonzero(v.reread[e - 47 : e] != old)
            if new != old and new != 0:
                real += 1
                if len(inside):
                    k = e - 47 + inside[0]
                    moved.append((v.px[e] / v.px[k] - 1) * new * 100)
                    early.append((e - k) * 5)
            elif len(inside):
                false += 1
        mv = np.array(moved)
        print(
            f"{m}: {real} turns kept at the 4h close, {len(moved)} visible earlier (median "
            f"{np.median(early):.0f} min); acting at the first sign got a better price by "
            f"mean {mv.mean():.2f}% median {np.median(mv):.2f}%; {false} false turns gone by the close"
        )


if __name__ == "__main__":
    if sys.argv[1] == "table":
        table(Path(sys.argv[2]))
    elif sys.argv[1] == "wait":
        wait(Path(sys.argv[2]))
    else:
        d, o, acc, win, g, names = sys.argv[2:8]
        run(Path(d), Path(o), acc, win, g, names.split(","))
