"""The indicator menu the AI technical analyst reads (ADR-080). Paper only, advisory.

Code computes the facts; the model judges which of them matter in the market of the moment.
Every figure here is computed from completed candles (no look-ahead) and, for the order book
and derivatives, from the hourly market-intel snapshot (ADR-073). A figure that cannot be
computed (too few bars, no volume from the exchange, no snapshot) is ``None``, never guessed.

The analyst may ask for different look-backs next time (``Tuning``): only values from the
fixed choices below are accepted, so the model shapes the facts without inventing them.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict

from .backtest import Bar

# The look-backs the analyst may pick from (bars of the decision timeframe).
CHOICES: dict[str, tuple[int, ...]] = {
    "rsi_bars": (7, 14, 21),
    "atr_bars": (7, 14, 21),
    "vwap_bars": (24, 48, 96),
    "profile_bars": (60, 120, 240),
    "range_bars": (20, 55),
}
PIVOT_BARS = 3  # a swing high/low needs this many lower/higher bars each side
PROFILE_BINS = 24
VALUE_AREA = 0.70  # share of volume inside the value area


# Every key a menu can hold; an indicator the analyst names must be one of these to be graded.
MENU_KEYS = (
    "price", "atr", "atr_pct", "atr_percentile_100", "rsi", "adx", "plus_di", "minus_di",
    "macd_hist_atr", "macd_hist_rising", "ema20_dist_atr", "ema50_dist_atr", "bollinger_pct_b",
    "bollinger_width_pct", "vwap_dist_atr", "day_vwap_dist_atr", "volume_vs_20bar_avg",
    "obv_20bar_direction", "profile_poc_dist_atr", "profile_vah_dist_atr",
    "profile_val_dist_atr", "nearest_swing_high_dist_atr", "nearest_swing_low_dist_atr",
    "range_high_dist_atr", "range_low_dist_atr", "funding_annual_pct", "oi_change_24h_pct",
    "crowding", "volume_vs_7d_avg", "depth_2pct_bid_usd", "depth_2pct_ask_usd",
    "book_imbalance", "liquidity_walls",
)  # fmt: skip


class Tuning(BaseModel):
    """Look-backs for the menu; the analyst may change them within ``CHOICES``."""

    model_config = ConfigDict(extra="forbid")

    rsi_bars: Literal[7, 14, 21] = 14
    atr_bars: Literal[7, 14, 21] = 14
    vwap_bars: Literal[24, 48, 96] = 24
    profile_bars: Literal[60, 120, 240] = 120
    range_bars: Literal[20, 55] = 20


def _r(x: float | None, digits: int = 4) -> float | None:
    if x is None or math.isnan(x) or math.isinf(x):
        return None
    return float(f"{x:.{digits}g}")


def _ema(xs: Sequence[float], n: int) -> list[float]:
    k, out = 2 / (n + 1), list[float]()
    for i, x in enumerate(xs):
        out.append(x if i == 0 else x * k + out[-1] * (1 - k))
    return out


def rsi(closes: Sequence[float], n: int) -> float | None:
    """Wilder's RSI of the last close; None with fewer than ``n + 1`` closes."""
    if len(closes) < n + 1:
        return None
    gains = [max(b - a, 0.0) for a, b in zip(closes, closes[1:], strict=False)]
    losses = [max(a - b, 0.0) for a, b in zip(closes, closes[1:], strict=False)]
    up, down = sum(gains[:n]) / n, sum(losses[:n]) / n
    for g, lo in zip(gains[n:], losses[n:], strict=True):
        up, down = (up * (n - 1) + g) / n, (down * (n - 1) + lo) / n
    if down == 0:
        return 100.0 if up > 0 else 50.0
    return 100 - 100 / (1 + up / down)


def true_ranges(bars: Sequence[Bar]) -> list[float]:
    """True range of every bar after the first."""
    out = []
    for prev, b in zip(bars, bars[1:], strict=False):
        h, lo, pc = float(b.high), float(b.low), float(prev.close)
        out.append(max(h - lo, abs(h - pc), abs(lo - pc)))
    return out


def atr(bars: Sequence[Bar], n: int) -> float | None:
    """Wilder's ATR of the last bar; None with too few bars."""
    tr = true_ranges(bars)
    if len(tr) < n:
        return None
    a = sum(tr[:n]) / n
    for x in tr[n:]:
        a = (a * (n - 1) + x) / n
    return a


def adx(bars: Sequence[Bar], n: int = 14) -> tuple[float | None, float | None, float | None]:
    """ADX, +DI and -DI (Wilder); Nones with fewer than ``2n + 1`` bars."""
    if len(bars) < 2 * n + 1:
        return None, None, None
    plus, minus = [], []
    for prev, b in zip(bars, bars[1:], strict=False):
        up, dn = float(b.high - prev.high), float(prev.low - b.low)
        plus.append(up if up > dn and up > 0 else 0.0)
        minus.append(dn if dn > up and dn > 0 else 0.0)
    tr = true_ranges(bars)
    s_tr, s_p, s_m = sum(tr[:n]), sum(plus[:n]), sum(minus[:n])
    dxs: list[float] = []
    pdi = mdi = 0.0
    for i in range(n, len(tr) + 1):
        if i > n:
            s_tr = s_tr - s_tr / n + tr[i - 1]
            s_p = s_p - s_p / n + plus[i - 1]
            s_m = s_m - s_m / n + minus[i - 1]
        pdi = 100 * s_p / s_tr if s_tr else 0.0
        mdi = 100 * s_m / s_tr if s_tr else 0.0
        dxs.append(100 * abs(pdi - mdi) / (pdi + mdi) if pdi + mdi else 0.0)
    if len(dxs) < n:
        return None, pdi, mdi
    a = sum(dxs[:n]) / n
    for d in dxs[n:]:
        a = (a * (n - 1) + d) / n
    return a, pdi, mdi


def vwap(bars: Sequence[Bar]) -> float | None:
    """Volume-weighted typical price of ``bars``; None when they carry no volume."""
    vol = sum(float(b.volume) for b in bars)
    if vol <= 0:
        return None
    return sum(float(b.high + b.low + b.close) / 3 * float(b.volume) for b in bars) / vol


def volume_profile(bars: Sequence[Bar], bins: int = PROFILE_BINS) -> dict[str, float] | None:
    """
    Point of control and value area of ``bars`` (each bar's volume spread over its range).

    Returns:
        dict | None: ``poc``, ``vah``, ``val`` prices; None without volume or range.
    """
    lo, hi = min(float(b.low) for b in bars), max(float(b.high) for b in bars)
    if hi <= lo or sum(float(b.volume) for b in bars) <= 0:
        return None
    step = (hi - lo) / bins
    hist = [0.0] * bins
    for b in bars:
        b_lo, b_hi, v = float(b.low), float(b.high), float(b.volume)
        first = min(int((b_lo - lo) / step), bins - 1)
        last = min(int((b_hi - lo) / step), bins - 1)
        for k in range(first, last + 1):
            hist[k] += v / (last - first + 1)
    poc = max(range(bins), key=hist.__getitem__)
    inside, a, z = hist[poc], poc, poc
    total = sum(hist)
    # Reason: the value area grows from the POC towards whichever neighbour holds more volume.
    while inside < VALUE_AREA * total and (a > 0 or z < bins - 1):
        below = hist[a - 1] if a > 0 else -1.0
        above = hist[z + 1] if z < bins - 1 else -1.0
        if above >= below:
            z += 1
            inside += hist[z]
        else:
            a -= 1
            inside += hist[a]
    return {"poc": lo + (poc + 0.5) * step, "vah": lo + (z + 1) * step, "val": lo + a * step}


def swings(bars: Sequence[Bar], k: int = PIVOT_BARS) -> tuple[list[float], list[float]]:
    """Confirmed swing highs and lows (``k`` bars each side), oldest first."""
    highs, lows = [], []
    for i in range(k, len(bars) - k):
        w = bars[i - k : i + k + 1]
        if bars[i].high == max(b.high for b in w):
            highs.append(float(bars[i].high))
        if bars[i].low == min(b.low for b in w):
            lows.append(float(bars[i].low))
    return highs, lows


def _pctile(xs: Sequence[float], x: float) -> float | None:
    return None if not xs else 100 * sum(1 for v in xs if v <= x) / len(xs)


def coin_menu(
    bars: Sequence[Bar], tuning: Tuning, market: dict[str, Any] | None = None
) -> dict[str, Any]:
    """
    Every indicator for one coin, from completed bars and the intel snapshot.

    Distances are in ATRs from the last close (positive: the level is above the price).

    Args:
        bars (Sequence[Bar]): Completed candles of the decision timeframe, oldest first.
        tuning (Tuning): Look-backs.
        market (dict | None): The coin's intel numbers (``trader.intel.market``), if fresh.

    Returns:
        dict[str, Any]: The menu (``None`` where a figure is unavailable).
    """
    closes = [float(b.close) for b in bars]
    px = closes[-1]
    a = atr(bars, tuning.atr_bars)

    def dist(level: float | None) -> float | None:
        return None if level is None or not a else _r((level - px) / a, 3)

    trs = true_ranges(bars)
    n = tuning.atr_bars
    atr_hist = [sum(trs[i - n : i]) / n for i in range(n, len(trs) + 1)][-100:]
    ema20, ema50 = _ema(closes, 20), _ema(closes, 50)
    macd = [f - s for f, s in zip(_ema(closes, 12), _ema(closes, 26), strict=True)]
    hist = [m - s for m, s in zip(macd, _ema(macd, 9), strict=True)]
    adx_v, pdi, mdi = adx(bars)
    last20 = closes[-20:]
    mean = sum(last20) / len(last20)
    sd = math.sqrt(sum((c - mean) ** 2 for c in last20) / len(last20))
    has_volume = any(b.volume > 0 for b in bars[-tuning.vwap_bars :])
    vols = [float(b.volume) for b in bars[-21:-1]]
    day = bars[-1].open_time_utc.date()
    today = [b for b in bars if b.open_time_utc.date() == day]
    prof = volume_profile(bars[-tuning.profile_bars :]) if has_volume else None
    highs, lows = swings(bars[-max(tuning.profile_bars, 60) :])
    above = [h for h in highs if h > px]
    below = [lo for lo in lows if lo < px]
    rng = bars[-tuning.range_bars :]
    obv = 0.0
    for prev, b in zip(bars[-21:], bars[-20:], strict=False):
        obv += float(b.volume) * (1 if b.close > prev.close else -1 if b.close < prev.close else 0)
    menu: dict[str, Any] = {
        "price": _r(px, 6),
        "atr": _r(a),
        "atr_pct": _r(a / px * 100 if a else None, 3),
        "atr_percentile_100": _r(_pctile(atr_hist, atr_hist[-1]) if atr_hist else None, 3),
        "rsi": _r(rsi(closes, tuning.rsi_bars), 3),
        "adx": _r(adx_v, 3),
        "plus_di": _r(pdi, 3),
        "minus_di": _r(mdi, 3),
        "macd_hist_atr": _r(hist[-1] / a if a else None, 3),
        "macd_hist_rising": hist[-1] > hist[-2] if len(hist) > 1 else None,
        "ema20_dist_atr": dist(ema20[-1]) if len(closes) >= 20 else None,
        "ema50_dist_atr": dist(ema50[-1]) if len(closes) >= 50 else None,
        "bollinger_pct_b": _r((px - (mean - 2 * sd)) / (4 * sd) if sd else None, 3),
        "bollinger_width_pct": _r(4 * sd / mean * 100 if mean else None, 3),
        "vwap_dist_atr": dist(vwap(bars[-tuning.vwap_bars :])) if has_volume else None,
        "day_vwap_dist_atr": dist(vwap(today)) if has_volume and today else None,
        "volume_vs_20bar_avg": _r(float(bars[-1].volume) / (sum(vols) / len(vols)), 3)
        if has_volume and vols and sum(vols) > 0
        else None,
        "obv_20bar_direction": None if not has_volume else (1 if obv > 0 else -1 if obv < 0 else 0),
        "profile_poc_dist_atr": dist(prof["poc"]) if prof else None,
        "profile_vah_dist_atr": dist(prof["vah"]) if prof else None,
        "profile_val_dist_atr": dist(prof["val"]) if prof else None,
        "nearest_swing_high_dist_atr": dist(min(above)) if above else None,
        "nearest_swing_low_dist_atr": dist(max(below)) if below else None,
        "range_high_dist_atr": dist(max(float(b.high) for b in rng)),
        "range_low_dist_atr": dist(min(float(b.low) for b in rng)),
    }
    if market:
        for k in (
            "funding_annual_pct",
            "oi_change_24h_pct",
            "crowding",
            "volume_vs_7d_avg",
            "depth_2pct_bid_usd",
            "depth_2pct_ask_usd",
            "book_imbalance",
        ):
            menu[k] = market.get(k)
        menu["liquidity_walls"] = [
            {**w, "dist_atr": dist(w.get("price"))}
            for w in (market.get("liquidity_walls") or [])
            if isinstance(w, dict)
        ]
    return menu


def build(
    bars: dict[str, list[Bar]],
    tuning: Tuning,
    market: dict[str, dict[str, Any]] | None,
    min_bars: int = 60,
) -> dict[str, dict[str, Any]]:
    """The menu of every coin with at least ``min_bars`` completed bars."""
    out = {}
    for m, series in bars.items():
        if len(series) >= min_bars:
            coin = m.split("-")[0].split("/")[0]
            out[m] = coin_menu(series, tuning, (market or {}).get(coin) or (market or {}).get(m))
    return out
