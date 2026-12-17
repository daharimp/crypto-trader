"""Indicator menu for the AI technical analyst (ADR-083). Values are TEST FIXTURES with no
market meaning."""

from __future__ import annotations

import math
from datetime import UTC, datetime, timedelta
from decimal import Decimal as D

import pytest
from pydantic import ValidationError

from trader.perps import ta_menu as tm
from trader.perps.backtest import Bar

T0 = datetime(2026, 1, 1, tzinfo=UTC)


def _bars(closes: list[float], vol: float = 10.0, spread: float = 1.0) -> list[Bar]:
    out = []
    for i, c in enumerate(closes):
        o = closes[i - 1] if i else c
        out.append(
            Bar(
                T0 + timedelta(hours=i),
                D(str(o)),
                D(str(max(o, c) + spread)),
                D(str(min(o, c) - spread)),
                D(str(c)),
                D(str(vol)),
            )
        )
    return out


def test_rsi_and_atr_on_known_series() -> None:
    up = [float(i) for i in range(1, 40)]
    assert tm.rsi(up, 14) == 100.0
    assert tm.rsi(list(reversed(up)), 14) == pytest.approx(0.0)
    assert tm.rsi(up[:10], 14) is None
    flat = _bars([100.0] * 30)  # every bar 99..101
    assert tm.atr(flat, 14) == pytest.approx(2.0)
    assert tm.atr(flat[:5], 14) is None


def test_uptrend_menu_reads_as_a_trend() -> None:
    closes = [100 + i * 0.8 + 2 * math.sin(i / 3) for i in range(150)]
    menu = tm.coin_menu(_bars(closes), tm.Tuning())
    assert menu["adx"] > 20 and menu["plus_di"] > menu["minus_di"]
    assert menu["ema50_dist_atr"] < 0  # the average trails below price
    assert menu["vwap_dist_atr"] < 0 and menu["rsi"] > 50
    assert menu["profile_poc_dist_atr"] is not None
    assert "liquidity_walls" not in menu  # no intel given


def test_vwap_and_profile_need_volume() -> None:
    bars = _bars([100 + (i % 5) for i in range(130)], vol=0.0)
    menu = tm.coin_menu(bars, tm.Tuning())
    assert menu["vwap_dist_atr"] is None and menu["profile_poc_dist_atr"] is None
    assert menu["volume_vs_20bar_avg"] is None and menu["rsi"] is not None


def test_volume_profile_finds_the_heavy_price() -> None:
    bars = _bars([100.0] * 50 + [110.0] * 5, vol=10.0)
    heavy = [dataclass_replace(b, volume=D(1000)) if b.close == 100 else b for b in bars]
    prof = tm.volume_profile(heavy)
    assert prof is not None and prof["val"] <= 100 <= prof["vah"]
    assert abs(prof["poc"] - 100) < abs(prof["poc"] - 110)


def dataclass_replace(b: Bar, **kw: object) -> Bar:
    import dataclasses

    return dataclasses.replace(b, **kw)  # type: ignore[arg-type]


def test_intel_figures_and_walls_join_the_menu() -> None:
    market = {
        "funding_annual_pct": -20.0,
        "crowding": "crowded_short",
        "liquidity_walls": [{"side": "bid", "price": 95.0, "usd": 1e6}, "junk"],
    }
    built = tm.build(
        {"SOL": _bars([100.0] * 80), "ETH": _bars([1.0] * 10)}, tm.Tuning(), {"SOL": market}
    )
    assert set(built) == {"SOL"}  # ETH has too few bars
    sol = built["SOL"]
    assert sol["crowding"] == "crowded_short" and sol["funding_annual_pct"] == -20.0
    (wall,) = sol["liquidity_walls"]
    assert wall["dist_atr"] < 0


def test_tuning_accepts_only_the_fixed_choices() -> None:
    assert tm.Tuning(rsi_bars=7).rsi_bars == 7
    with pytest.raises(ValidationError):
        tm.Tuning(rsi_bars=5)  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        tm.Tuning(made_up=3)  # type: ignore[call-arg]
