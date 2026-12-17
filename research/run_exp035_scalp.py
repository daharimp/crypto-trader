"""EXP-2026-035: a purpose-built fast 20-50x scalp on 5-minute BTC/ETH (research, paper only).

Owner, 2026-12-17: why did 50x fail, and "50x to 100x leverage plays should not be held too
long". EXP-2026-034 put the 4h trend setup at 50x (stop 0.5% away): 87% of trades stopped,
64% within 4 hours, and 78% of the stopped trades were right about direction within 3 days.
This tests a setup built for tight stops instead: short holds, near targets, a time stop.

Rules (pre-registered grid, every cell reported):
- Data: Binance spot 5m candles, BTC and ETH, 2022-01 .. 2026-11 (dev 2022-2023, hold 2024 on).
- Trend filter: the last closed 1h close above (long) / below (short) its 1h EMA 50, and the
  EMA rising / falling over the last 3 hours.
- Entry: a 5m close beyond the highest high (long) / lowest low (short) of the previous N
  5m bars, in the trend's direction; fill at the next bar's open. One position per coin.
- Stop: S % from entry (S = the owner's 20-30% of collateral at 50x is 0.4-0.6%).
  Take-profit at T x S. Time stop: close at the open after H hours.
- Within one 5m bar that touches both the stop and the target, the stop counts (cautious).
- Costs: 0.02% fee + 0.01% slippage a side (3 bps), funding 0.0016%/h of size (cautious;
  real funding is two-sided).
- Results in R (1R = the stop distance); fees are counted in R too. Equity: 2% of equity at
  risk per trade, both coins in one account, compounding. Leverage does not enter the
  arithmetic except through liquidation, which at 50x sits about 1.8% away, beyond every stop.

Usage: python research/run_exp035_scalp.py <data_dir>
Past data, not a forecast.
"""

from __future__ import annotations

import itertools
import json
import sys
from pathlib import Path

import numpy as np

FEE = 0.0003  # a side, fee + slippage
FUND_H = 0.000016  # of size per hour
RISK = 0.02
SPLIT = np.datetime64("2024-01-01T00:00")
GRID = {
    "N": (12, 36),  # breakout lookback in 5m bars (1h, 3h)
    "S": (0.004, 0.006, 0.010),  # stop distance
    "T": (1.0, 1.5, 2.0),  # target in R
    "H": (1, 4),  # time stop in hours
}


def load(path: Path) -> tuple[np.ndarray, np.ndarray]:
    raw = np.genfromtxt(path, delimiter=",", skip_header=1, dtype=None, encoding="utf-8")
    t = np.array([np.datetime64(r[0].rstrip("Z")) for r in raw], dtype="datetime64[m]")
    ohlc = np.array([[r[1], r[2], r[3], r[4]] for r in raw], dtype=float)
    return t, ohlc


def trend(t: np.ndarray, c: np.ndarray) -> np.ndarray:
    """+1 / -1 / 0 per 5m bar from the last closed 1h bar (EMA 50, rising over 3h)."""
    hour = t.astype("datetime64[h]")
    last = np.flatnonzero(np.r_[hour[1:] != hour[:-1], True])  # last 5m bar of each hour
    hc = c[last]
    ema = np.empty_like(hc)
    a = 2 / 51
    ema[0] = hc[0]
    for i in range(1, len(hc)):
        ema[i] = a * hc[i] + (1 - a) * ema[i - 1]
    st = np.zeros(len(hc))
    up = (hc > ema) & (ema > np.r_[np.full(3, np.nan), ema[:-3]])
    dn = (hc < ema) & (ema < np.r_[np.full(3, np.nan), ema[:-3]])
    st[up], st[dn] = 1, -1
    st[:60] = 0
    out = np.zeros(len(c))
    # Reason: a 5m bar may use only hours that had closed before it opened.
    idx = np.searchsorted(last, np.arange(len(c)), side="left") - 1
    ok = idx >= 0
    out[ok] = st[idx[ok]]
    return out


def trades(t: np.ndarray, x: np.ndarray, tr: np.ndarray, n: int, s: float, tgt: float, h: int):
    """Yield (entry time, R result net of costs) for one coin."""
    o, hi, lo, c = x[:, 0], x[:, 1], x[:, 2], x[:, 3]
    hh = np.lib.stride_tricks.sliding_window_view(hi, n).max(axis=1)
    ll = np.lib.stride_tricks.sliding_window_view(lo, n).min(axis=1)
    prev_hh = np.r_[np.full(n, np.nan), hh[:-1]]  # high of the n bars before bar i
    prev_ll = np.r_[np.full(n, np.nan), ll[:-1]]
    sig = np.where((tr > 0) & (c > prev_hh), 1, np.where((tr < 0) & (c < prev_ll), -1, 0))
    bars_h = h * 12
    i, end = 0, len(c) - 2
    out = []
    while i < end:
        d = sig[i]
        if d == 0:
            i += 1
            continue
        j = i + 1
        e = o[j]
        stop = e * (1 - d * s)
        take = e * (1 + d * s * tgt)
        res, k = None, j
        last = min(j + bars_h, len(c) - 1)
        while k < last:
            hit_stop = lo[k] <= stop if d > 0 else hi[k] >= stop
            hit_take = hi[k] >= take if d > 0 else lo[k] <= take
            if hit_stop:
                # Reason: a gap through the stop fills at the open, not the stop.
                px = min(o[k], stop) if d > 0 else max(o[k], stop)
                res = (px - e) * d / e
                break
            if hit_take:
                res = (take - e) * d / e
                break
            k += 1
        if res is None:
            res = (o[last] - e) * d / e  # time stop at the open after H hours
        held_h = (k - j + 1) / 12
        cost = 2 * FEE + FUND_H * held_h
        out.append((t[j], (res - cost) / s))
        i = k + 1
    return out


def equity(entries: list[tuple[np.datetime64, float]]) -> dict[str, float]:
    if not entries:
        return {"trades": 0}
    entries.sort()
    r = np.array([x[1] for x in entries])
    eq = np.cumprod(1 + RISK * r)
    peak = np.maximum.accumulate(eq)
    days = (entries[-1][0] - entries[0][0]) / np.timedelta64(1, "D")
    years = max(days / 365.25, 1e-9)
    return {
        "trades": len(r),
        "trades_day": round(len(r) / max(days, 1), 2),
        "win_pct": round(float((r > 0).mean() * 100), 1),
        "avg_r": round(float(r.mean()), 3),
        "cagr_at_2pct": round(float((eq[-1]) ** (1 / years) - 1) * 100, 1)
        if eq[-1] > 0
        else -100.0,
        "max_dd": round(float((1 - eq / peak).max() * 100), 1),
    }


def main(data: Path) -> None:
    coins = {}
    for m in ("btc", "eth"):
        t, x = load(data / f"{m}_5m.csv")
        coins[m] = (t, x, trend(t, x[:, 3]))
    for n, s, tgt, h in itertools.product(*GRID.values()):
        allt = []
        for t, x, tr in coins.values():
            allt += trades(t, x, tr, n, s, tgt, h)
        dev = [e for e in allt if e[0] < SPLIT]
        hold = [e for e in allt if e[0] >= SPLIT]
        cost_r = round((2 * FEE) / s, 3)
        print(json.dumps({"N": n, "S%": s * 100, "T": tgt, "H": h, "fee_R": cost_r,
                          "dev": equity(dev), "hold": equity(hold)}), flush=True)  # fmt: skip


if __name__ == "__main__":
    main(Path(sys.argv[1]))
