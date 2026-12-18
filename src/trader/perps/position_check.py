"""Re-check every open trade against its entry setup and the market now (ADR-089). Paper only.

Owner, 2026-12-18 05:04 UTC: "exit time should depend on the setup confidence current market
conditions and be assesed throughout the open position against current market conditions not
just blindly wait on the SL. maybe if sell/buy volume goes up it may invalidate". The owner
chose (card, 05:04 UTC) to leave turns to the AI rather than a coded exit (EXP-2026-037), so
these facts go to the AI step each time it is asked about a position:

* the setup the trade opened on: the sizing confidence and ``setup_check`` at entry;
* the same check now, for the trade's side and against it;
* volume pressure: the volume of the last ``PRESSURE_BARS`` candles that closed against the
  trade, over the volume of those that closed with it (Kraken's candles carry no buy/sell
  split, so a candle's direction stands in for who was in control);
* plain-words flags when any of these say the reason for the trade is gone.

Nothing here changes a position; the AI's call still goes through its usual checks.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from .ai_authority import setup_check
from .backtest import Bar
from .math import PerpSide
from .simulator import PaperPerpsAccount

PRESSURE_BARS = 6
PRESSURE_FLAG = 1.5  # against-volume this many times the with-volume is flagged
LOOKBACK_BARS = 120


def _iso(t: datetime) -> str:
    return t.isoformat().replace("+00:00", "Z")


def record_entries(
    acct: PaperPerpsAccount, meta: dict[str, Any], bars: dict[str, list[Bar]]
) -> None:
    """
    Remember the setup each newly opened position was taken on (``meta["entry_setup"]``).

    Args:
        acct (PaperPerpsAccount): The account after this bar's orders.
        meta (dict[str, Any]): The session's saved facts; updated in place.
        bars (dict[str, list[Bar]]): Completed decision candles per market up to this bar.
    """
    saved: dict[str, dict[str, Any]] = meta.setdefault("entry_setup", {})
    for m in [m for m in saved if m not in acct.positions]:
        saved.pop(m)
    for m, p in acct.positions.items():
        opened = _iso(p.opened_at)
        if saved.get(m, {}).get("opened") == opened:
            continue
        score = acct.confidence.get(m)
        check = setup_check(bars[m][-LOOKBACK_BARS:]) if bars.get(m) else None
        saved[m] = {
            "opened": opened,
            "side": p.side.value,
            "confidence": None if score is None else f"{score:.2f}",
            "setup_check": None if check is None else check[p.side.value],
        }
    if not saved:
        meta.pop("entry_setup", None)


def volume_pressure(side: PerpSide, bars: list[Bar]) -> float | None:
    """Volume of recent candles that closed against ``side`` over those that closed with it."""
    recent = bars[-PRESSURE_BARS:]
    if len(recent) < PRESSURE_BARS:
        return None
    up = sum(float(b.volume) for b in recent if b.close > b.open)
    down = sum(float(b.volume) for b in recent if b.close < b.open)
    with_, against = (up, down) if side == PerpSide.LONG else (down, up)
    if with_ <= 0:
        return None if against <= 0 else 99.0
    return round(against / with_, 2)


def position_check(side: PerpSide, bars: list[Bar], entry: dict[str, Any] | None) -> dict[str, Any]:
    """
    The facts on whether an open trade's reason still holds.

    Args:
        side (PerpSide): The trade's side.
        bars (list[Bar]): Completed decision candles, oldest first.
        entry (dict[str, Any] | None): What ``record_entries`` saved for it, if anything.

    Returns:
        dict[str, Any]: ``entry``, ``now`` (setup with and against), ``volume_against_vs_with``
        and ``flags`` (empty when nothing says the trade's reason is gone).
    """
    other = PerpSide.SHORT if side == PerpSide.LONG else PerpSide.LONG
    check = setup_check(bars[-LOOKBACK_BARS:])
    pressure = volume_pressure(side, bars)
    flags: list[str] = []
    if check[other.value] == "ok":
        flags.append(f"volume, RSI and momentum now confirm a {other.value} setup")
    if "momentum (MACD histogram) not with this side" in check[side.value]:
        flags.append("momentum no longer with the trade")
    if pressure is not None and pressure >= PRESSURE_FLAG:
        flags.append(
            f"volume on candles against the trade is {pressure}x the volume with it "
            f"(last {PRESSURE_BARS} candles)"
        )
    if entry and entry.get("setup_check") == "ok" and check[side.value] != "ok":
        flags.append("the setup it opened on no longer holds")
    return {
        "entry": None
        if entry is None
        else {k: entry.get(k) for k in ("confidence", "setup_check")},
        "now": {"with_trade": check[side.value], "against_trade": check[other.value]},
        "volume_against_vs_with": pressure,
        "flags": flags,
    }


def facts(
    meta: dict[str, Any], market: str, side: PerpSide, bars: dict[str, list[Bar]]
) -> dict[str, Any] | None:
    """``position_check`` for one held market, or None without candles."""
    if not bars.get(market):
        return None
    entry = (meta.get("entry_setup") or {}).get(market)
    if entry is not None and entry.get("side") != side.value:
        entry = None
    return position_check(side, bars[market], entry)
