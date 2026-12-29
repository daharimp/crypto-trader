"""EXP-2026-039: fewer trend flips, and no entries on the weakest setups (daily review 2026-12-22).

On Dec 20-22 every bot turned ETH short, long and short again within hours, and each turn lost.
Two ideas, fixed before the runs:

* the side must settle before the bot follows it: ``H4`` reads only completed 4h candles (degen
  reads 4h candles plus the newest hourly close); ``C2``/``C3`` follow a new side only after 2/3
  bars in a row agree;
* ``F15``/``F30`` skip an entry whose setup score (ADR-054) is under 0.15/0.30. A flip still
  closes the old position. The Dec 20-22 ETH longs scored 0.05-0.11.

Cells may be combined with ``+``. The loop is ``exp024_lib.run`` (real ``PaperPerpsAccount``, live
configs, decide at the close, fill at the next open) on BTC, ETH and SOL, with the live 8-16%
size range set by the setup score. Not modelled: the AI step, chart TP1 (fixed 2R instead), the
slow 30-day flip, funding. Past data, not a forecast.

Usage: python research/run_exp039.py <data_dir> <cache_dir> <account> <window> <cell>[,<cell>...]
Windows: dev, hold, recent, or a year (2020 to 2026).
       python research/run_exp039.py --session <data_dir> <perps config file> <from> <to>
runs the production session (trader.perps.audit_replay) over the same candles, off and on.
"""

from __future__ import annotations

import dataclasses
import json
import sys
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import exp023_lib as base
import exp024_lib as lib
import numpy as np

from trader.perps.audit_replay import AsOfFeed, replay
from trader.perps.math import PerpSide
from trader.perps.params import load_perps_params
from trader.perps.simulator import PaperPerpsAccount

COINS = ("BTC", "ETH", "SOL")
ACCOUNTS = {
    "main": ("jupiter.yaml", "4h"),
    "degen": ("jupiter-degen.yaml", "1h"),
    "spot-perps": ("jupiter-spot-perps.yaml", "4h"),
}
WINDOWS = {
    "dev": (datetime(2020, 10, 1, tzinfo=UTC), datetime(2024, 1, 1, tzinfo=UTC)),
    "hold": (datetime(2024, 1, 1, tzinfo=UTC), datetime(2026, 11, 24, tzinfo=UTC)),
    "recent": (datetime(2026, 11, 24, tzinfo=UTC), datetime(2026, 12, 22, tzinfo=UTC)),
}
for _y in range(2020, 2027):  # calendar years, each from a fresh account
    WINDOWS[str(_y)] = (
        max(datetime(_y, 1, 1, tzinfo=UTC), WINDOWS["dev"][0]),
        min(datetime(_y + 1, 1, 1, tzinfo=UTC), WINDOWS["recent"][1]),
    )
H4, DAY = timedelta(hours=4), timedelta(days=1)
Parts = dict[datetime, tuple[float, bool | None, bool | None]]


def settle(raw: lib.Series, k: int) -> lib.Series:
    """The side once ``k`` bars in a row agree on it; the earlier side until then."""
    out: lib.Series = {}
    now, last, streak = None, None, 0
    for t, s in raw.items():
        streak = streak + 1 if s == last else 1
        last = s
        if streak >= k:
            now = s
        out[t] = now
    return out


def completed_only(feed: lib.Feed) -> dict[str, lib.Series]:
    """The live signal read from completed 4h candles only."""

    def build(m: str) -> lib.Series:
        fn, out, key, side = base.live_signal(), {}, None, None
        for t, _, done in feed.views(m):
            now = (len(done), done[-1], done[0]) if done else None
            if now != key:
                key, side = now, fn(done)
            out[t] = side
        return out

    return {m: feed._series("sig-done4h", m, lambda m=m: build(m)) for m in COINS}


def score_parts(data: Path, coin: str) -> Parts:
    """Per 4h close time: trend strength, 50 over 200, last day over its 200-day average."""
    rows = base.load(data, coin, "4h")
    c = np.array([float(r[4]) for r in rows])
    path = np.concatenate([[0.0], np.cumsum(np.abs(np.diff(c)))])
    er = np.full(len(c), np.nan)
    er[180:] = np.abs(c[180:] - c[:-180]) / (path[180:] - path[:-180])
    total = np.concatenate([[0.0], np.cumsum(c)])
    days = [(r[0] + H4, c[i]) for i, r in enumerate(rows) if (r[0] + H4).hour == 0]
    day_view: bool | None = None
    j, closes, out = 0, [], {}
    for i, r in enumerate(rows):
        at = r[0] + H4
        while j < len(days) and days[j][0] <= at:
            closes.append(days[j][1])
            j += 1
            day_view = closes[-1] > np.mean(closes[-200:]) if len(closes) >= 200 else None
        prev = er[max(0, i - 540) : i]
        prev = prev[~np.isnan(prev)]
        strength = 0.5
        if len(prev) >= 180 and not np.isnan(er[i]):
            strength = float(((prev < er[i]).sum() + (prev == er[i]).sum() / 2) / len(prev))
        view = None
        if i >= 199:
            view = (total[i + 1] - total[i - 49]) / 50 > (total[i + 1] - total[i - 199]) / 200
        out[at] = (strength, view, day_view)
    return out


class ScoredAccount(PaperPerpsAccount):
    """Sizes by the setup score and may refuse entries under a floor (research)."""

    parts: dict[str, Parts]
    sig: dict[str, lib.Series]
    step: timedelta
    floor: float
    low: list[tuple[str, datetime]]

    def score(self, market: str, side: PerpSide, now: datetime) -> float:
        """The ADR-054 composite at a decision, from candles closed by then."""
        votes = [self.sig[o].get(now - self.step) for o in COINS if o != market]
        at = now.replace(hour=now.hour // 4 * 4)
        while at not in self.parts[market]:
            at -= H4
        strength, *views = self.parts[market][at]
        long = side == PerpSide.LONG
        agree = sum(0.5 if v is None else float(bool(v) == long) for v in views) / 2
        # Reason: with no other coin the live score counts breadth as 0.5 (perps.confidence).
        breadth = sum(v == side for v in votes) / len(votes) if votes else 0.5
        return (breadth + strength + agree) / 3

    def open(self, market, side, marks, now):  # type: ignore[no-untyped-def]
        """Refuse a weak setup, else size it by its score."""
        s = self.score(market, side, now)
        if s < self.floor:
            return None
        self.confidence[market] = Decimal(str(round(s, 4)))
        return super().open(market, side, marks, now)


def buckets(events: list[dict[str, Any]]) -> dict[str, str]:
    """Trades, win rate and mean net return on collateral by setup score."""
    live: dict[str, tuple[float, float, float]] = {}
    seen: dict[str, list[float]] = {}
    for e in events:
        m = e.get("market")
        if e["event"] == "OPENED":
            live[m] = (float(e["confidence"]), float(e["collateral_usd"]), -float(e["fee_usd"]))
        elif e["event"] in ("CLOSED", "TAKE_PROFIT") and m in live:
            s, coll, net = live[m]
            net += float(e["pnl_usd"]) - float(e["fees_usd"])
            live[m] = (s, coll, net)
            if e["event"] == "CLOSED":
                name = "<.15" if s < 0.15 else "<.30" if s < 0.3 else "<.60" if s < 0.6 else ">=.60"
                seen.setdefault(name, []).append(net / coll * 100)
                del live[m]
    return {
        k: f"n{len(v)} win{sum(x > 0 for x in v) / len(v) * 100:.0f}% avg{sum(v) / len(v):+.1f}%"
        for k, v in sorted(seen.items())
    }


def session_check(data: Path, file: str, start: datetime, end: datetime) -> None:
    """Replay the production session, rules only, with ``trend_read`` off and on."""
    series: dict[tuple[str, str], list[list[float]]] = {}
    for m in COINS:
        for tf in ("1h", "4h"):
            rows = [r for r in base.load(data, m, tf) if start - 260 * DAY < r[0] < end]
            series[m, tf] = [[r[0].timestamp() * 1000, *map(float, r[1:5]), 1.0] for r in rows]
        days: dict[float, list[float]] = {}
        for t, o, h, lo, c, _ in series[m, "4h"]:
            day = t // 86_400_000 * 86_400_000
            d = days.setdefault(day, [day, o, h, lo, c, 1.0])
            d[2], d[3], d[4] = max(d[2], h), min(d[3], lo), c
        series[m, "1d"] = list(days.values())
    params = load_perps_params(None, file)
    for read in (None, "closed"):
        res = replay(
            file,
            dataclasses.replace(params, trend_read=read),
            AsOfFeed(series),
            start,
            end,
            timeframe="1h",
            signal_name=base.LIVE_SIGNAL,
        )
        flips = sum(e["reason"] == "SIGNAL_CHANGED" for e in res.closed())
        opens = sum(e["event"] == "OPENED" for e in res.events)
        end_usd, dd = round(res.end_equity_usd), round(res.max_drawdown_pct, 1)
        print(f"{file} trend_read={read}: {end_usd} dd {dd}% opens {opens} flips {flips}")


def main(data: Path, cache: Path, account: str, window: str, cells: list[str]) -> None:
    """Replay each cell and print one JSON line per cell."""
    file, tf = ACCOUNTS[account]
    params = load_perps_params(None, file)
    feed = lib.build_feed(data, tf, list(COINS), cache)
    parts = {m: score_parts(data, m) for m in COINS}
    lib.PaperPerpsAccount = ScoredAccount  # type: ignore[misc]
    for cell in cells:
        rules = set(cell.split("+"))
        sig = completed_only(feed) if "H4" in rules else feed.signals()
        k = next((int(r[1:]) for r in rules if r[0] == "C"), 1)
        sig = {m: settle(s, k) for m, s in sig.items()}
        ScoredAccount.parts, ScoredAccount.sig = parts, sig
        ScoredAccount.step = base.STEP[tf]
        ScoredAccount.floor = next((int(r[1:]) / 100 for r in rules if r[0] == "F"), 0.0)
        res = lib.run(params, feed, *WINDOWS[window], signals=sig)
        keep = ("cagr", "sharpe", "dd", "end", "trades", "flips", "stop_share", "worst_day")
        out = {"account": account, "window": window, "cell": cell}
        out |= {n: round(res.stats[n], 2) for n in keep}
        if cell == "BASE":
            out |= {"by_score": buckets(res.events)}
        print(json.dumps(out), flush=True)


if __name__ == "__main__":
    if sys.argv[1] == "--session":
        first, last = (datetime.fromisoformat(a).replace(tzinfo=UTC) for a in sys.argv[4:6])
        session_check(Path(sys.argv[2]), sys.argv[3], first, last)
        sys.exit()
    main(Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3], sys.argv[4], sys.argv[5].split(","))
