"""Reversal against the trend (ADR-077): when a coin breaks out the other way, flip small.

The shared trend rule (ADR-044) changes side only when its averages cross, which can take
weeks. This detector runs next to it on the same closes, one step per decision bar:

* It switches on when the close breaks the extreme of the previous ``breakout_bars`` closes
  against the trend: above the highest close in a downtrend (a reversal long), below the
  lowest in an uptrend (a reversal short).
* It switches off when the close crosses back through the extreme of the previous
  ``breakout_bars // 2`` closes the other way (the bounce failed), or when the trend rule
  turns and agrees with it (then it is an ordinary trend trade).

It remembers whether it is on between bars, so the caller keeps that state per coin.
EXP-2026-031: 5-10 day breakouts lost money on every paper account in both periods; only
20-30 day breakouts (120-180 4h bars) came out near even, so the setting starts there.
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Any

from .math import PerpSide
from .simulator import PaperPerpsAccount

MIN_BREAKOUT_BARS = 30
MAX_BREAKOUT_BARS = 360


def step_reversal(
    on: PerpSide | None,
    trend: PerpSide | None,
    closes: list[Decimal],
    breakout_bars: int,
) -> PerpSide | None:
    """
    Advance the reversal state by one decision bar.

    Args:
        on (PerpSide | None): The reversal side that was on after the previous bar, or None.
        trend (PerpSide | None): The trend rule's side at this bar (None while warming up).
        closes (list[Decimal]): Closes up to the decision bar, oldest first.
        breakout_bars (int): Closes the breakout is measured against.

    Returns:
        PerpSide | None: The reversal side now on (always against ``trend``), or None.

    Raises:
        ValueError: If ``breakout_bars`` is outside ``MIN_BREAKOUT_BARS..MAX_BREAKOUT_BARS``.
    """
    if not MIN_BREAKOUT_BARS <= breakout_bars <= MAX_BREAKOUT_BARS:
        raise ValueError(
            f"breakout_bars must be {MIN_BREAKOUT_BARS}..{MAX_BREAKOUT_BARS}, not {breakout_bars}"
        )
    if trend is None or len(closes) <= breakout_bars:
        return None
    against = PerpSide.LONG if trend == PerpSide.SHORT else PerpSide.SHORT
    last = closes[-1]
    prev = closes[-breakout_bars - 1 : -1]
    half = closes[-breakout_bars // 2 - 1 : -1]
    if on is not None and on != against:
        on = None  # Reason: the trend rule turned and now points the same way.
    if on == PerpSide.LONG and last < min(half):
        on = None
    elif on == PerpSide.SHORT and last > max(half):
        on = None
    if on is None:
        if against == PerpSide.LONG and last > max(prev):
            on = PerpSide.LONG
        elif against == PerpSide.SHORT and last < min(prev):
            on = PerpSide.SHORT
    return on


def apply_reversals(
    acct: PaperPerpsAccount,
    meta: dict[str, Any],
    targets: dict[str, PerpSide | None],
    views: dict[str, list[Decimal]],
    at: datetime,
) -> set[str]:
    """
    Step each coin's reversal state and point its target at a reversal that is on.

    The state is kept in the session's saved facts (``meta["reversals"]``) so a restart
    carries it over. Each change is journaled as ``REVERSAL_ON`` or ``REVERSAL_OFF``.

    Args:
        acct (PaperPerpsAccount): The account (its settings and journal).
        meta (dict[str, Any]): The session's saved facts; updated in place.
        targets (dict[str, PerpSide | None]): The trend rule's side per market; a market with
            a reversal on is changed in place to the reversal side.
        views (dict[str, list[Decimal]]): The closes each signal read.
        at (datetime): Event time.

    Returns:
        set[str]: Markets whose target is now a reversal; empty when the setting is off.
    """
    bars = acct.params.reversal_breakout_bars
    if bars is None:
        meta.pop("reversals", None)
        return set()
    state: dict[str, str] = meta.setdefault("reversals", {})
    flips: set[str] = set()
    for m, trend in targets.items():
        was = PerpSide(state[m]) if m in state else None
        now = step_reversal(was, trend, views[m], bars)
        if now != was:
            side = now if now is not None else was
            assert side is not None
            acct._log(
                at,
                "REVERSAL_ON" if now is not None else "REVERSAL_OFF",
                market=m,
                side=side.value,
                trend=None if trend is None else trend.value,
                breakout_bars=bars,
            )
        if now is None:
            state.pop(m, None)
            continue
        state[m] = now.value
        targets[m] = now
        flips.add(m)
    return flips
