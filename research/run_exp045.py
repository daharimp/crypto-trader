"""EXP-2026-045: adapt main and degen to a choppy market, based on factors (owner, 2026-12-29).

The rules-only replay of the week of Dec 21-27 lost about 20% on main and 23% on degen while
BTC, ETH and SOL chopped sideways. Owner, 2026-12-29 00:40 UTC: "adapt", "based on factors".

Chop score, per coin, at each completed 4h close, from candles closed by then: the average of
four readings, each ranked 0 to 1 against its own previous 540 values (90 days), 1 = choppiest:
``er30`` and ``er10`` (30- and 10-day efficiency ratio, low = choppy), ``cross`` (times the close
crossed its 50-bar average in the last 60 bars), ``sep`` (gap between the 50 and 200 averages in
typical daily moves, small = choppy).

Every response acts on NEW trades only; an open trade keeps its stop, ladder and trend exit, so
there is no coded market-turned exit and no forced flip. Every trade opens with the 30% stop.
``s`` = score, ``ramp`` = 0 at s <= 0.4 rising to 1 at s >= 0.8.

* ``SIT60``/``SIT70``: no new trade while s > 0.6/0.7.
* ``SIZE``: position size times 1 - 0.75 * ramp (down to a quarter).
* ``WIDE``: liquidation buffer times 1 + ramp: lower leverage, so the same 30% stop sits up to
  twice as far away in price and the position is smaller.
* ``QUICK``: take-profits at 1R/2R/3R instead of 2R/4R/6R when s > 0.6 at entry.
* ``REST``: after a losing trade the coin rests 24 hours if s > 0.6 at that moment.
* ``LOSS3``: own results as the factor: half size after three losing trades in a row, until a win.
* ``FADE``: while s > 0.6 and the coin has no trend trade, trade the range instead of the trend:
  buy 1.5 standard deviations under the 20-bar average, sell 1.5 above, out at the average.
* ``COMBO``: SIZE + WIDE + QUICK.

Controls: ``K<n>`` every trade at n% of its size; ``B<n>`` buffer times n%; ``QALL`` quick ladder
always. ``<cell>@<days>`` runs a cell with the score moved in time (wrapped inside the window): the
same habits at the wrong moments. A factor that knows something must beat both.

ROUND 2 (added after round 1 and ``run_exp045_factors.py``, before its own runs): nothing in
round 1 passed, and chop did not go with worse trades. Rising volatility did in all four
account-windows (so did volume and the setup score, more weakly): ``h`` = 5-day over 30-day volatility of 4h returns. Same pass rule.

* ``HOT``: size times 1 - 0.75 * ramp, ramp 0 at h <= 0.9 rising to 1 at h >= 1.5.
* ``HOTSIT``: no new trade while h > 1.3.
* ``FASTVOL``: buffer times max(1, h): leverage from the faster of the two volatilities.

This choice was made on the same data it is tested on, so a pass here is weaker evidence.

PASS RULE (written before any run; per account). A response passes only if all hold vs BASE:
1. Sharpe is higher in dev and in hold;
2. max drawdown is at most 2 points deeper in dev and in hold;
3. the window ``recent`` (Nov 24 - Dec 27 2026) does not end lower;
4. its mean Sharpe gain over dev and hold beats at least 18 of 20 time-shifted copies;
5. it beats its constant control (same average size or buffer, or QALL) on mean Sharpe.
With 9 responses on 2 accounts, about one pass at step 4 is expected by luck alone.
"hold" has been used by 20+ earlier experiments: it is a second check, not a clean test.

Loop: ``exp024_lib.run`` as in EXP-2026-039 (real ``PaperPerpsAccount``, live configs, 8-16% size
by setup score, degen trend from closed 4h candles). Not modelled: AI step, chart TP1 (2R
instead), slow 30-day flip, funding. Past data, not a forecast.

Usage: python research/run_exp045.py <data_dir> <cache_dir> <account> <window> <cell>[,<cell>...]
"""

from __future__ import annotations

import dataclasses
import json
import random
import sys
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import exp023_lib as base
import exp024_lib as lib
import numpy as np
import run_exp039 as x39

from trader.perps.math import PerpSide
from trader.perps.params import load_perps_params

D = Decimal
COINS = x39.COINS
H4 = timedelta(hours=4)
WINDOWS = {
    "dev": x39.WINDOWS["dev"],
    "hold": x39.WINDOWS["hold"],
    "recent": (datetime(2026, 11, 24, tzinfo=UTC), datetime(2026, 12, 28, tzinfo=UTC)),
    "week": (datetime(2026, 12, 21, tzinfo=UTC), datetime(2026, 12, 28, tzinfo=UTC)),
}
RANK, MIN_RANK = 540, 180
# Reason: the study ran at the 8-16% then live; UD-49 halved the settings files afterwards.
SIZES = {"min_collateral_per_position_pct": D(8), "max_collateral_per_position_pct": D(16)}
QUICK = ((D(1), D(25)), (D(2), D(25)), (D(3), D(50)))
Scores = dict[datetime, float]


def _rank(x: np.ndarray) -> np.ndarray:
    """Share of the previous ``RANK`` values below each value (ties count half)."""
    out = np.full(len(x), np.nan)
    for i in range(len(x)):
        prev = x[max(0, i - RANK) : i]
        prev = prev[~np.isnan(prev)]
        if len(prev) >= MIN_RANK and not np.isnan(x[i]):
            out[i] = ((prev < x[i]).sum() + (prev == x[i]).sum() / 2) / len(prev)
    return out


def _sma(c: np.ndarray, n: int) -> np.ndarray:
    total = np.concatenate([[0.0], np.cumsum(c)])
    out = np.full(len(c), np.nan)
    out[n - 1 :] = (total[n:] - total[:-n]) / n
    return out


def factors(c: np.ndarray) -> dict[str, np.ndarray]:
    """The four ranked readings per 4h close, 1 = choppiest."""
    n = len(c)
    path = np.concatenate([[0.0], np.cumsum(np.abs(np.diff(c)))])

    def er(k: int) -> np.ndarray:
        out = np.full(n, np.nan)
        out[k:] = np.abs(c[k:] - c[:-k]) / (path[k:] - path[:-k])
        return out

    s50, s200 = _sma(c, 50), _sma(c, 200)
    above = c > s50
    crossed = np.concatenate([[0.0], (above[1:] != above[:-1]).astype(float)])
    crossed[:50] = np.nan
    cross = np.full(n, np.nan)
    ret = np.concatenate([[np.nan], np.diff(c) / c[:-1]])
    sep = np.full(n, np.nan)
    for i in range(n):
        if i >= 110:
            cross[i] = crossed[i - 59 : i + 1].sum()
        if i >= 200:
            sep[i] = abs(s50[i] - s200[i]) / c[i] / (ret[i - 179 : i + 1].std() * 6**0.5)
    return {
        "er30": 1 - _rank(er(180)),
        "er10": 1 - _rank(er(60)),
        "cross": _rank(cross),
        "sep": 1 - _rank(sep),
    }


def chop(data: Path, coin: str) -> tuple[Scores, dict[datetime, float]]:
    """Chop score and distance from the 20-bar average (in deviations) per 4h close time."""
    rows = base.load(data, coin, "4h")
    c = np.array([float(r[4]) for r in rows])
    score = np.mean(np.stack(list(factors(c).values())), axis=0)
    z = np.full(len(c), np.nan)
    for i in range(19, len(c)):
        w = c[i - 19 : i + 1]
        z[i] = (c[i] - w.mean()) / w.std() if w.std() > 0 else 0.0
    at = [r[0] + H4 for r in rows]
    return (
        {t: float(v) for t, v in zip(at, score, strict=True) if not np.isnan(v)},
        {t: float(v) for t, v in zip(at, z, strict=True) if not np.isnan(v)},
    )


def heat(data: Path, coin: str) -> Scores:
    """5-day over 30-day volatility of 4h returns per 4h close time."""
    rows = base.load(data, coin, "4h")
    c = np.array([float(r[4]) for r in rows])
    ret = np.concatenate([[np.nan], np.diff(c) / c[:-1]])
    return {
        rows[i][0] + H4: float(ret[i - 29 : i + 1].std() / ret[i - 179 : i + 1].std())
        for i in range(180, len(c))
    }


def shifted(scores: Scores, start: datetime, end: datetime, days: float) -> Scores:
    """The window's scores moved ``days`` later in time, wrapped around inside the window."""
    ts = [t for t in scores if start <= t <= end]
    k = round(days * 6) % len(ts)
    vals = [scores[t] for t in ts]
    return dict(zip(ts, vals[-k:] + vals[:-k], strict=True))


class AdaptiveAccount(x39.ScoredAccount):
    """The paper account with the chop responses (research)."""

    rules: frozenset[str]
    chops: dict[str, Scores]
    heats: dict[str, Scores]
    zs: dict[str, dict[datetime, float]]
    size_k: Decimal
    buffer_k: Decimal

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.ladders: dict[str, Any] = {}
        self.fades: set[str] = set()
        self.losses = 0
        self.used: list[tuple[float, float]] = []  # (size multiple, buffer multiple) per open
        self.entries: list[tuple[str, datetime, float]] = []

    def chop_at(self, market: str, now: datetime) -> float:
        """The score known at ``now``; 0 (act as today) while there is none."""
        return self.chops[market].get(now.replace(hour=now.hour // 4 * 4), 0.0)

    def open(self, market, side, marks, now):  # type: ignore[no-untyped-def]
        """Open with the size, buffer and ladder the score asks for."""
        s = self.chop_at(market, now)
        for r in self.rules:
            if r.startswith("SIT") and s > int(r[3:]) / 100:
                return None
        h = self.heats[market].get(now.replace(hour=now.hour // 4 * 4), 0.0)
        if "HOTSIT" in self.rules and h > 1.3:
            return None
        ramp = D(str(round(min(max((s - 0.4) / 0.4, 0.0), 1.0), 4)))
        size, buffer, full = self.size_k, self.buffer_k, self.params
        if "SIZE" in self.rules:
            size *= 1 - D("0.75") * ramp
        if "WIDE" in self.rules:
            buffer *= 1 + ramp
        if "HOT" in self.rules:
            size *= 1 - D("0.75") * D(str(round(min(max((h - 0.9) / 0.6, 0.0), 1.0), 4)))
        if "FASTVOL" in self.rules:
            buffer *= D(str(round(max(1.0, h), 4)))
        if "LOSS3" in self.rules and self.losses >= 3:
            size *= D("0.5")
        quick = "QALL" in self.rules or ("QUICK" in self.rules and s > 0.6)
        ladder = QUICK if quick else full.take_profits
        self.params = dataclasses.replace(
            full,
            max_collateral_per_position_pct=full.max_collateral_per_position_pct * size,
            min_collateral_per_position_pct=full.min_collateral_per_position_pct * size,
            liquidation_buffer_daily_moves=full.liquidation_buffer_daily_moves * buffer,
        )
        decision = super().open(market, side, marks, now)
        self.params = full
        if market in self.positions:
            self.ladders[market] = ladder
            self.used.append((float(size), float(buffer)))
            self.entries.append((market, now, s))
        return decision

    def _take_profits(self, m, favorable, close, now):  # type: ignore[no-untyped-def]
        full = self.params
        self.params = dataclasses.replace(full, take_profits=self.ladders[m])
        super()._take_profits(m, favorable, close, now)
        self.params = full

    def _rest(self, market, net_usd, clock, now):  # type: ignore[no-untyped-def]
        self.losses = self.losses + 1 if net_usd < 0 else 0
        self.fades.discard(market)
        if "REST" in self.rules and net_usd < 0 and self.chop_at(market, clock) > 0.6:
            self.cooldown_until[market] = clock + timedelta(hours=24)

    def apply_signal(self, market, target, marks, now, decided_at=None):  # type: ignore[no-untyped-def]
        """Follow the trend, or fade the range while it is choppy and no trend trade is open."""
        if "FADE" in self.rules:
            z = self.zs[market].get(now.replace(hour=now.hour // 4 * 4), 0.0)
            held = self.positions.get(market)
            if held is not None and market in self.fades:
                out = z >= 0 if held.side == PerpSide.LONG else z <= 0
                if out:
                    self.close(market, marks, now, reason="SIGNAL_CHANGED")
                return
            wants_new = held is None or held.side != target
            if wants_new and self.chop_at(market, now) > 0.6:
                if held is not None:
                    self.close(market, marks, now, reason="SIGNAL_CHANGED")
                side = PerpSide.LONG if z <= -1.5 else PerpSide.SHORT if z >= 1.5 else None
                super().apply_signal(market, side, marks, now, decided_at)
                if market in self.positions:
                    self.fades.add(market)
                return
        super().apply_signal(market, target, marks, now, decided_at)


def trades(events: list[dict[str, Any]], entries: list[tuple[str, datetime, float]]) -> list[Any]:
    """(score at entry, net return % of collateral) per closed trade (liquidations: BASE has none)."""
    score = {(m, t.isoformat()): s for m, t, s in entries}
    live: dict[str, list[float]] = {}
    out = []
    for e in events:
        m = str(e.get("market"))
        if e["event"] == "OPENED":
            s = score[m, e["at_utc"]]
            live[m] = [s, float(e["collateral_usd"]), -float(e["fee_usd"])]
        elif e["event"] in ("CLOSED", "TAKE_PROFIT"):
            live[m][2] += float(e["pnl_usd"]) - float(e["fees_usd"])
            if e["event"] == "CLOSED":
                s, coll, net = live.pop(m)
                out.append((s, net / coll * 100))
    return out


def by_chop(done: list[Any]) -> dict[str, str]:
    """Closed trades by the score at entry: count, win rate, mean and standard error."""
    out = {}
    for lo, hi in ((0, 0.3), (0.3, 0.45), (0.45, 0.6), (0.6, 0.7), (0.7, 1.01)):
        r = np.array([x for s, x in done if lo <= s < hi])
        if len(r) > 1:
            se = r.std(ddof=1) / len(r) ** 0.5
            win = (r > 0).mean() * 100
            out[f"{lo}-{hi}"] = f"n{len(r)} win{win:.0f}% avg{r.mean():+.1f}% se{se:.1f}"
    return out


def shift_days(window: str) -> list[int]:
    """Twenty fixed time shifts, at least 60 days from either end of the window."""
    start, end = WINDOWS[window]
    rng = random.Random(44)  # noqa: S311 - a fixed seed, not security
    return sorted(rng.sample(range(60, (end - start).days - 60), 20))


def main(data: Path, cache: Path, account: str, window: str, cells: list[str]) -> None:
    """Replay each cell and print one JSON line per cell."""
    file, tf = x39.ACCOUNTS[account]
    params = dataclasses.replace(load_perps_params(None, file), **SIZES)
    feed = lib.build_feed(data, tf, list(COINS), cache)
    start, end = WINDOWS[window]
    sig = x39.completed_only(feed) if params.trend_read == "closed" else feed.signals()
    cls = AdaptiveAccount
    cls.parts, cls.sig = {m: x39.score_parts(data, m) for m in COINS}, sig
    cls.step, cls.floor = base.STEP[tf], 0.0
    both = {m: chop(data, m) for m in COINS}
    hot = {m: heat(data, m) for m in COINS}
    cls.zs = {m: b[1] for m, b in both.items()}
    made: list[AdaptiveAccount] = []

    class Tracked(cls):  # type: ignore[misc, valid-type]
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            super().__init__(*args, **kwargs)
            made.append(self)

    lib.PaperPerpsAccount = Tracked  # type: ignore[misc]
    todo = [
        c for x in cells for c in ([f"{x[:-1]}{d}" for d in shift_days(window)]
        if x.endswith("@@") else [x])
    ]  # fmt: skip
    for cell in todo:
        rule, _, days = cell.partition("@")
        cls.chops, cls.heats = {m: b[0] for m, b in both.items()}, hot
        if days:
            cls.heats = {m: shifted(s, start, end, float(days)) for m, s in hot.items()}
            cls.chops = {m: shifted(s, start, end, float(days)) for m, s in cls.chops.items()}
        names = {"COMBO": "SIZE+WIDE+QUICK"}.get(rule, rule).split("+")
        cls.rules = frozenset(names)
        cls.size_k = next((D(r[1:]) / 100 for r in names if r[0] == "K"), D(1))
        cls.buffer_k = next((D(r[1:]) / 100 for r in names if r[0] == "B" and r != "BASE"), D(1))
        res = lib.run(params, feed, start, end, signals=sig)
        acct = made[-1]
        keep = ("cagr", "sharpe", "dd", "end", "trades", "flips", "stop_share", "worst_day")
        out: dict[str, Any] = {"account": account, "window": window, "cell": cell}
        out |= {n: round(res.stats[n], 3) for n in keep}
        if acct.used:
            out["mean_size"] = round(float(np.mean([u[0] for u in acct.used])), 3)
            out["mean_buffer"] = round(float(np.mean([u[1] for u in acct.used])), 3)
        if not days and window in ("dev", "hold"):
            eq = sorted(res.daily_equity.items())
            ends = {d.year: v for d, v in eq}
            prev, years = float(params.starting_collateral_usd), {}
            for y, v in ends.items():
                years[y], prev = round((v / prev - 1) * 100), v
            out["years"] = years
        if cell == "BASE":
            out["by_chop"] = by_chop(trades(res.events, acct.entries))
        print(json.dumps(out), flush=True)


if __name__ == "__main__":
    main(Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3], sys.argv[4], sys.argv[5].split(","))
