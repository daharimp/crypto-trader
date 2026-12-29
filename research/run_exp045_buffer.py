"""EXP-2026-045 follow-up: degen at main's liquidation buffer (4 daily moves instead of 3).

Not a chop response. The constant controls that were run from ``B115`` to ``B200`` beat degen's
live buffer in dev, hold and recent (buffer 4 itself does not in dev), so this checks one natural
value, main's own 4, two ways:
``boot`` a paired bootstrap of the Sharpe gain (30-day blocks of days, 4,000 draws, both arms on
the same days), and ``session`` the production session (``trader.perps.audit_replay``, rules only,
chart and breakeven rules included) from a fresh account over given dates.
The candidate was picked after seeing the controls, so all of this is in-sample evidence.

Usage: python research/run_exp045_buffer.py boot <data_dir> <cache_dir> <window>
       python research/run_exp045_buffer.py session <data_dir> <from> <to>
Past data, not a forecast.
"""

from __future__ import annotations

import dataclasses
import json
import sys
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import exp023_lib as base
import exp024_lib as lib
import numpy as np
import run_exp039 as x39
import run_exp045 as x45

from trader.perps.audit_replay import AsOfFeed, replay
from trader.perps.params import load_perps_params

FILE = "jupiter-degen.yaml"
BUFFERS = (Decimal(3), Decimal(4))


def boot(data: Path, cache: Path, window: str) -> None:
    """Sharpe of both arms and a 90% range of the gain."""
    params = dataclasses.replace(load_perps_params(None, FILE), **x45.SIZES)
    feed = lib.build_feed(data, "1h", list(x45.COINS), cache)
    sig, cls = x39.completed_only(feed), x39.ScoredAccount
    cls.parts, cls.sig = {m: x39.score_parts(data, m) for m in x45.COINS}, sig
    cls.step, cls.floor = base.STEP["1h"], 0.0
    lib.PaperPerpsAccount = cls  # type: ignore[misc]
    arms, stats = [], {}
    for b in BUFFERS:
        p = dataclasses.replace(params, liquidation_buffer_daily_moves=b)
        res = lib.run(p, feed, *x45.WINDOWS[window], signals=sig)
        eq = np.array([v for _, v in sorted(res.daily_equity.items())])
        arms.append(np.diff(eq) / eq[:-1])
        keep = ("cagr", "sharpe", "dd", "trades")
        stats[str(b)] = {k: round(res.stats[k], 2) for k in keep}
    x = np.stack(arms)
    n, rng = x.shape[1], np.random.default_rng(44)
    gains = []
    for _ in range(4000):
        at = (rng.integers(0, n, n // 30 + 1)[:, None] + np.arange(30)).ravel()[:n] % n
        s = x[:, at].mean(axis=1) / x[:, at].std(axis=1) * 365**0.5
        gains.append(s[1] - s[0])
    lo, hi = np.percentile(gains, [5, 95])
    out = {"window": window, "arms": stats, "gain_90": [round(lo, 2), round(hi, 2)]}
    print(json.dumps(out | {"share_positive": round(float(np.mean(np.array(gains) > 0)), 3)}))


def session(data: Path, start: datetime, end: datetime) -> None:
    """The production session from a fresh account, at both buffers."""
    series: dict[tuple[str, str], list[list[float]]] = {}
    for m in x45.COINS:
        for tf in ("1h", "4h"):
            rows = [r for r in base.load(data, m, tf) if start - 260 * x39.DAY < r[0] < end]
            series[m, tf] = [[r[0].timestamp() * 1000, *map(float, r[1:5]), 1.0] for r in rows]
        days: dict[float, list[float]] = {}
        for t, o, h, lo, c, _ in series[m, "4h"]:
            day = t // 86_400_000 * 86_400_000
            d = days.setdefault(day, [day, o, h, lo, c, 1.0])
            d[2], d[3], d[4] = max(d[2], h), min(d[3], lo), c
        series[m, "1d"] = list(days.values())
    params = dataclasses.replace(load_perps_params(None, FILE), **x45.SIZES)
    out: dict[str, object] = {"from": str(start.date()), "to": str(end.date())}
    for b in BUFFERS:
        p = dataclasses.replace(params, liquidation_buffer_daily_moves=b)
        kw = {"timeframe": "1h", "signal_name": base.LIVE_SIGNAL}
        res = replay(FILE, p, AsOfFeed(series), start, end, **kw)
        opens = sum(e["event"] == "OPENED" for e in res.events)
        out[str(b)] = [
            round(float(res.end_equity_usd)),
            round(float(res.max_drawdown_pct), 1),
            opens,
        ]
    print(json.dumps(out), flush=True)


if __name__ == "__main__":
    if sys.argv[1] == "boot":
        boot(Path(sys.argv[2]), Path(sys.argv[3]), sys.argv[4])
    else:
        a, b = (datetime.fromisoformat(v).replace(tzinfo=UTC) for v in sys.argv[3:5])
        session(Path(sys.argv[2]), a, b)
