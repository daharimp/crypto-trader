"""Chart levels for the first take-profit (ADR-079, EXP-2026-033).

The ladder (ADR-045) measures every take-profit in R, the distance from entry to the opening
stop. With ``take_profit_1_chart_max_r`` set, TP1 sits instead just in front of the nearest
chart level in the trade's direction: a confirmed 4h swing low for a short (support), a
confirmed 4h swing high for a long (resistance). Only levels between ``MIN_R`` and the
setting count; when there is none, TP1 stays at its R value. TP2 and TP3 are unchanged.

A swing high is a 4h candle whose high is the highest of the ``PIVOT_BARS`` candles on either
side; it is known only once the last of those candles has closed, so a level never comes
from the future. Levels older than ``LOOKBACK`` are ignored.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime, timedelta
from decimal import Decimal
from typing import TYPE_CHECKING

from .math import PerpSide

if TYPE_CHECKING:
    # Reason: backtest imports the simulator, which imports this module.
    from .backtest import Bar

PIVOT_BARS = 3
FOUR_HOURS = timedelta(hours=4)
LOOKBACK = timedelta(days=180)
# Reason: a level closer than 1R would bank before the trade has earned its own risk, and
# price often turns just before a level, so the target sits a tenth of R in front of it.
MIN_R = Decimal(1)
FRONT_R = Decimal("0.1")


def swing_levels(
    candles: Sequence[Bar], decided_at: datetime
) -> tuple[list[Decimal], list[Decimal]]:
    """
    Swing highs and lows of 4h candles, confirmed by ``decided_at``.

    Args:
        candles (Sequence[Bar]): 4h candles, oldest first (a forming one is ignored).
        decided_at (datetime): Close time of the decision bar.

    Returns:
        tuple[list[Decimal], list[Decimal]]: (highs, lows) from the last ``LOOKBACK``.
    """
    done = [c for c in candles if c.open_time_utc + FOUR_HOURS <= decided_at]
    highs: list[Decimal] = []
    lows: list[Decimal] = []
    k = PIVOT_BARS
    for i in range(k, len(done) - k):
        if done[i].open_time_utc < decided_at - LOOKBACK:
            continue
        window = done[i - k : i + k + 1]
        if done[i].high == max(c.high for c in window):
            highs.append(done[i].high)
        if done[i].low == min(c.low for c in window):
            lows.append(done[i].low)
    return highs, lows


def chart_take_profit(
    side: PerpSide,
    entry: Decimal,
    stop: Decimal,
    levels: tuple[list[Decimal], list[Decimal]],
    max_r: Decimal,
) -> Decimal | None:
    """
    TP1 just in front of the nearest chart level between ``MIN_R`` and ``max_r``.

    Args:
        side (PerpSide): Trade direction.
        entry (Decimal): Entry price.
        stop (Decimal): Opening stop (R is its distance from entry).
        levels (tuple[list[Decimal], list[Decimal]]): (swing highs, swing lows).
        max_r (Decimal): Farthest level that counts, in R.

    Returns:
        Decimal | None: The target price, or None when no level is in range (or R is 0).
    """
    r = abs(entry - stop)
    if r == 0:
        return None
    sign = Decimal(1) if side == PerpSide.LONG else Decimal(-1)
    pool = levels[0] if side == PerpSide.LONG else levels[1]
    dist = sorted((lvl - entry) * sign / r for lvl in pool)
    near = next((x for x in dist if MIN_R <= x <= max_r), None)
    if near is None:
        return None
    return entry + sign * (near - FRONT_R) * r
