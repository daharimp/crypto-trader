"""Coded "market turned" exit with re-entry only on a good setup (ADR-089). Paper only.

Owner, 2026-12-17 18:53 UTC: "dont go for the quick flip. when the trend flips like it did
today. exit and reposition in a good setup look at volume rsi and momentum". Until ADR-089
this lived only in the AI's prompt (ADR-087); here it is a rule that runs next to the trend
rule on the account's own decision candles, one step per bar:

* **Turn on**: the setup against the trend side (``ai_authority.setup_check``: volume at or
  above its 20-bar average, RSI(14) 50-75 long or 25-50 short, MACD histogram on that side
  and moving that way) is "ok" on ``CONFIRM_BARS`` bars in a row.
* **While on**: the trend position is closed and the coin stays flat. The turn side opens at
  the account's smallest size (with its stop and ladder) only on a *later* bar whose setup
  for that side is "ok" again, never on the bar the turn began (no quick flip). Once open it
  is held while the turn lasts.
* **Turn off**: the close crosses back through its ``HOLD_EMA_BARS``-bar EMA, or the trend
  rule comes round to the turn's side (then it is an ordinary trend trade). A new turn
  then needs a fresh run of ``CONFIRM_BARS`` confirming bars.

EXP-2026-037 (research/run_exp037.py): none of 24 versions of this rule beat the plain trend
rule on main, degen or spot-perps, 2020-2026, so it starts on separate paper copies
(``turn_exit: stage`` in their settings) that are compared with the rules-only copies.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from .ai_authority import setup_check
from .backtest import Bar
from .math import PerpSide
from .simulator import PaperPerpsAccount

# Detector settings chosen in EXP-2026-037 (the least costly version); not risk values.
CONFIRM_BARS = 3
HOLD_EMA_BARS = 50
LOOKBACK_BARS = 120  # candles handed to setup_check and the EMA; both settle well inside this


def _ema_last(xs: list[float], n: int) -> float:
    k, e = 2 / (n + 1), xs[0]
    for x in xs[1:]:
        e += k * (x - e)
    return e


def step_turn(
    state: dict[str, Any], trend: PerpSide | None, bars: list[Bar], bar_iso: str
) -> tuple[PerpSide | None, bool]:
    """
    Advance one coin's turn state by one decision bar.

    Args:
        state (dict[str, Any]): The coin's saved state (``side``, ``since``, ``streak``);
            updated in place.
        trend (PerpSide | None): The trend rule's side at this bar (None while warming up).
        bars (list[Bar]): Completed decision candles up to this bar, oldest first.
        bar_iso (str): This bar's open time, to tell a later bar from the turn's first one.

    Returns:
        tuple[PerpSide | None, bool]: The turn side now on (or None), and whether this bar
        may open it (setup "ok" for that side and not the bar the turn began).
    """
    if trend is None or not bars:
        state.clear()
        return None, False
    window = bars[-LOOKBACK_BARS:]
    setup = setup_check(window)
    against = PerpSide.LONG if trend == PerpSide.SHORT else PerpSide.SHORT
    on = PerpSide(state["side"]) if state.get("side") else None
    if on is not None and on != against:
        on = None  # Reason: the trend rule came round to the turn's side.
    if on is not None:
        closes = [float(b.close) for b in window]
        ema = _ema_last(closes, HOLD_EMA_BARS)
        if not (closes[-1] > ema if on == PerpSide.LONG else closes[-1] < ema):
            on = None
    streak = int(state.get("streak", 0)) + 1 if setup[against.value] == "ok" else 0
    state["streak"] = streak
    if on is None and streak >= CONFIRM_BARS and not state.get("side"):
        on = against
        state["since"] = bar_iso
        state["streak"] = 0  # Reason: a later turn needs its own run of confirming bars.
    if on is None:
        if state.get("side"):
            state["streak"] = 0  # Reason: a turn that just ended does not restart at once.
        state.pop("side", None)
        state.pop("since", None)
        return None, False
    state["side"] = on.value
    return on, setup[on.value] == "ok" and state.get("since") != bar_iso


def apply_turns(
    acct: PaperPerpsAccount,
    meta: dict[str, Any],
    targets: dict[str, PerpSide | None],
    trends: dict[str, PerpSide | None],
    bars: dict[str, list[Bar]],
    skip: set[str],
    bar_iso: str,
    at: datetime,
) -> set[str]:
    """
    Step each coin's turn and point its target at "flat" or the turn side.

    The state is kept in the session's saved facts (``meta["turns"]``) so a restart carries
    it over. Turns starting and ending are journaled as ``TURN_ON`` / ``TURN_OFF``.

    Args:
        acct (PaperPerpsAccount): The account (its settings, positions and journal).
        meta (dict[str, Any]): The session's saved facts; updated in place.
        targets (dict[str, PerpSide | None]): The side each market is headed for; changed in
            place to None (stay out) or the turn side while a turn is on.
        trends (dict[str, PerpSide | None]): The trend rule's own side per market.
        bars (dict[str, list[Bar]]): Completed decision candles per market up to this bar.
        skip (set[str]): Markets another overlay already points elsewhere (a slow-flip
            reversal, ADR-077); their turn state still advances but their target is kept.
        bar_iso (str): This bar's open time.
        at (datetime): Event time.

    Returns:
        set[str]: Markets whose target is now the turn side (opened at the smallest size).
    """
    if acct.params.turn_exit is None:
        meta.pop("turns", None)
        return set()
    states: dict[str, dict[str, Any]] = meta.setdefault("turns", {})
    turned: set[str] = set()
    for m, trend in trends.items():
        st = states.setdefault(m, {})
        was = st.get("side")
        side, may_open = step_turn(st, trend, bars.get(m, []), bar_iso)
        if (side.value if side else None) != was:
            acct._log(
                at,
                "TURN_ON" if side is not None else "TURN_OFF",
                market=m,
                side=(side.value if side else was),
                trend=None if trend is None else trend.value,
            )
        if not st:
            states.pop(m, None)
        if side is None or m in skip:
            continue
        held = acct.positions.get(m)
        if (held is not None and held.side == side) or may_open:
            targets[m] = side
            turned.add(m)
        else:
            targets[m] = None  # Reason: exit and stay flat until a later good setup.
    return turned
