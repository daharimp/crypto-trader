"""What the trend rule read, told to the AI in words it cannot get wrong (ADR-101). Paper only.

The rule (``trader.regimes.trend``) compares the 10/30-bar averages while a market ranges and
the 50/200-bar averages otherwise. The AI used to get only the 50/200 averages and a side, so
when the 10/30 pair had decided it could not see why, and it explained the side with the wrong
averages (EXP-2026-044). This only adds facts: it picks no side and decides nothing.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any

from trader.domain.enums import TrendState
from trader.regimes import trend

_SIDES = {TrendState.TRENDING_UP: "long", TrendState.TRENDING_DOWN: "short"}

PROMPT = """`rule` says what the trend rule read on this bar (always 4h candles, also when
`last_1h_bars_ohlc` is shown; null while it warms up): whether the market is `ranging` or
`trending`, which two averages decided (10/30 while ranging, 50/200 otherwise), their values
and the side they give. The rule compares those two averages with each other, not with the
price. While ranging, that side can go against `trend_sma50` and `trend_sma200`; it is on
purpose, so that alone is no reason to skip an entry or to close. If an `entry` or an open
position that is not flipping has the other side than `rule`, a slow breakout against the
trend or an earlier call of yours opened it, also on purpose: judge it by `position_check`
and its own evidence. `price_vs_sma50_pct` and `price_vs_sma200_pct` are above zero when the
price is ABOVE that average: read the sign before you write "above" or "below"."""


def facts(closes: list[Decimal]) -> dict[str, Any] | None:
    """
    The averages behind the rule's side, from the same closes the rule read.

    Args:
        closes (list[Decimal]): Closes the signal read, oldest first.

    Returns:
        dict[str, Any] | None: Market state, the deciding pair with its values and side;
        None while the rule is still warming up.
    """
    if len(closes) < trend.SLOW:
        return None
    ranging = trend.is_ranging(closes)
    fast, slow = (trend.RANGE_FAST, trend.RANGE_SLOW) if ranging else (trend.FAST, trend.SLOW)
    return {
        "market_is": "ranging" if ranging else "trending",
        "averages_used": f"{fast}/{slow}",
        f"sma{fast}": _num(_mean(closes, fast)),
        f"sma{slow}": _num(_mean(closes, slow)),
        # Reason: ask the rule itself, so this fact can never disagree with the bot.
        "side": _SIDES.get(trend.trend_from_closes(closes)),
    }


def price_vs(price: Decimal, closes: list[Decimal]) -> dict[str, float]:
    """
    How far ``price`` is above (+) or below (-) the 50- and 200-bar averages, in percent.

    Args:
        price (Decimal): The decision's fill price.
        closes (list[Decimal]): Closes the signal read, oldest first.

    Returns:
        dict[str, float]: One entry per average with enough closes.
    """
    out = {}
    for n in (trend.FAST, trend.SLOW):
        if len(closes) >= n and (avg := _mean(closes, n)) > 0:
            out[f"price_vs_sma{n}_pct"] = float(f"{(price / avg - 1) * 100:.2f}")
    return out


def _mean(closes: list[Decimal], n: int) -> Decimal:
    return sum(closes[-n:], Decimal(0)) / n


def _num(x: Decimal) -> float:
    return float(f"{x:.6g}")
