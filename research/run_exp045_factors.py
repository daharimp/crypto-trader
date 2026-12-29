"""EXP-2026-045, second look: which factors at entry went with better or worse trades?

Exploratory, written after the pre-registered table found no response that passes. It takes the
unchanged bot's own trades (the BASE cell) and gives, per factor known at entry, the Spearman
rank correlation with the trade's net return on collateral, in dev and in hold. A factor is
worth a test only if it has the same sign in both windows on both accounts and |t| of 2 or more
somewhere. Trades in different coins overlap in time, so the t values are too large.

Usage: python research/run_exp045_factors.py <data_dir> <cache_dir> <account> <window>
Past data, not a forecast.
"""

from __future__ import annotations

import dataclasses
import json
import sys
from datetime import datetime
from decimal import Decimal
from pathlib import Path

import exp023_lib as base
import exp024_lib as lib
import numpy as np
import run_exp039 as x39
import run_exp045 as x45

from trader.perps.params import load_perps_params

COINS = x45.COINS


def readings(data: Path, coin: str) -> dict[str, dict[datetime, float]]:
    """Factor values per 4h close time, from candles closed by then."""
    rows = base.load(data, coin, "4h")
    c = np.array([float(r[4]) for r in rows])
    with open(data / f"{coin.lower()}_4h.csv", encoding="utf-8") as f:
        next(f)
        vol = np.array([float(x.split(",")[5]) for x in f])
    out = dict(x45.factors(c))
    n = len(c)
    ret = np.concatenate([[np.nan], np.diff(c) / c[:-1]])
    calm, surge, heat = (np.full(n, np.nan) for _ in range(3))
    for i in range(200, n):
        month = ret[i - 179 : i + 1].std()
        calm[i] = month
        surge[i] = ret[i - 29 : i + 1].std() / month  # 5-day against 30-day volatility
        heat[i] = vol[i - 5 : i + 1].mean() / vol[i - 179 : i + 1].mean()  # last day's volume
    out |= {"vol_level": x45._rank(calm), "vol_rising": surge, "volume": heat}
    at = [r[0] + x45.H4 for r in rows]
    return {k: dict(zip(at, map(float, v), strict=True)) for k, v in out.items()}


def spearman(x: np.ndarray, y: np.ndarray) -> tuple[float, float]:
    """Rank correlation (ties averaged) and its t value."""

    def rank(v: np.ndarray) -> np.ndarray:
        _, inv, cnt = np.unique(v, return_inverse=True, return_counts=True)
        return (np.cumsum(cnt) - (cnt - 1) / 2)[inv]

    r = float(np.corrcoef(rank(x), rank(y))[0, 1])
    return r, r * ((len(x) - 2) / (1 - r * r)) ** 0.5


def main(data: Path, cache: Path, account: str, window: str) -> None:
    """Print one JSON line: factor -> [rank correlation, t, trades]."""
    file, tf = x39.ACCOUNTS[account]
    params = dataclasses.replace(load_perps_params(None, file), **x45.SIZES)
    feed = lib.build_feed(data, tf, list(COINS), cache)
    sig = x39.completed_only(feed) if params.trend_read == "closed" else feed.signals()
    cls = x39.ScoredAccount
    cls.parts, cls.sig = {m: x39.score_parts(data, m) for m in COINS}, sig
    cls.step, cls.floor = base.STEP[tf], 0.0
    lib.PaperPerpsAccount = cls  # type: ignore[misc]
    events = lib.run(params, feed, *x45.WINDOWS[window], signals=sig).events
    known = {m: readings(data, m) for m in COINS}
    names = [*known["BTC"], "setup_score", "long", "coin_last_lost", "losses_in_row"]
    live: dict[str, tuple[dict[str, float], float, float]] = {}
    last: dict[str, float] = {}
    row, done = 0, []
    for e in events:
        m = str(e.get("market"))
        if e["event"] == "OPENED":
            t = datetime.fromisoformat(e["at_utc"])
            t = t.replace(hour=t.hour // 4 * 4)
            f = {k: v.get(t, np.nan) for k, v in known[m].items()}
            f |= {"setup_score": float(e["confidence"]), "long": float(e["side"] == "long")}
            f |= {"coin_last_lost": last.get(m, np.nan), "losses_in_row": float(row)}
            live[m] = (f, float(e["collateral_usd"]), -float(e["fee_usd"]))
        elif e["event"] in ("CLOSED", "TAKE_PROFIT"):
            f, coll, net = live[m]
            net += float(Decimal(e["pnl_usd"]) - Decimal(e["fees_usd"]))
            live[m] = (f, coll, net)
            if e["event"] == "CLOSED":
                done.append((f, net / coll * 100))
                del live[m]
                last[m], row = float(net < 0), row + 1 if net < 0 else 0
    out = {}
    for k in names:
        x = np.array([f[k] for f, _ in done])
        y = np.array([r for _, r in done])
        ok = ~np.isnan(x)
        r, t = spearman(x[ok], y[ok])
        out[k] = [round(r, 3), round(t, 1), int(ok.sum())]
    print(json.dumps({"account": account, "window": window, "factors": out}))


if __name__ == "__main__":
    main(Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3], sys.argv[4])
