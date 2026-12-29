"""Full AI authority on a paper perps account (ADR-087, owner 2026-12-17). Paper only.

With ``ai_authority: full`` (and ``ai_decisions: act``) the AI step may also ``close`` a
position at any R when the trend turns, and ``open`` a coin either way, but only on a
confirmed setup (``setup_check``: volume, RSI and momentum all agree with the side) and never
on the bar it exited that coin. Owner, 2026-12-17 18:53 UTC: "dont go for the quick flip ...
exit and reposition in a good setup look at volume rsi and momentum". The code keeps the last
word on risk: it sizes every trade, gives it the account's stop and ladder, and never lets a
call remove a stop or upsize.

The side the AI chose is remembered in the session's saved facts (``meta["ai_steer"]``,
``{market: {"side", "opened"}}``) so the trend rule does not undo it on the next bar. A steer
ends when the rule comes round to the same side, when the trade it opened closes (stop,
take-profit, AI exit), or when the open is refused (risk limits, daily stop).
"""

from __future__ import annotations

import dataclasses
import json
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

from .backtest import Bar
from .math import PerpSide
from .simulator import PaperPerpsAccount

PROMPT = """FULL (owner, ADR-087). You trade this account together with the trend rule.
Besides the calls above you may:
- close any open position at any R, winning or losing, when the trend has turned against it;
- on an `entry` coin, open the other side instead (open, side);
- on a `flat` coin (no position, nothing due), open long or short (open, side).
No quick flips: never open a coin on the bar you closed it. Reposition only in a good setup:
each coin's `setup_check` says, per side, whether volume, RSI and momentum confirm it ("ok")
or what is missing; an open on a side that is not "ok" is refused. Act when price action,
volume, funding/open interest, the macro view or the TA read show the market has turned; hold
when they do not. Every trade keeps a stop: you never size a trade, widen or remove a stop.
A rules-only copy of this account runs next to it and your results are compared with it, so
act on evidence, not on every wiggle."""

# ADR-106: the owner's ``exits`` mode (see ``ai_mode``).
EXITS_PROMPT = """EXITS ONLY (owner, ADR-106). The trend rule opens every trade; you decide how
trades end. This replaces the limits above where they differ. You may:
- on any open position, at any R, winning or losing: close, or tighten_stop; and take_profit
  while it is in profit. Do it when the trend has turned against it; hold when it has not;
- on an `entry` coin: hold (let it open) or skip (with skip_basis).
You may NOT open, re-enter or choose a side: `open` and `enter` are refused. A coin you close
waits for the next UTC day, then the rule may open it again, so a close gives up the rest of
that move. Every trade keeps a stop: you never size a trade, widen or remove a stop.
A rules-only copy of this account runs next to it and your results are compared with it, so
act on evidence, not on every wiggle."""

# The setup a reposition needs (owner: "volume rsi and momentum"); not risk values.
RSI_BARS = 14
RSI_LONG = (Decimal(50), Decimal(75))  # momentum up, not yet stretched
RSI_SHORT = (Decimal(25), Decimal(50))
VOLUME_BARS = 20
MIN_VOLUME_RATIO = Decimal(1)  # the last bar trades at least its 20-bar average


def _ema(xs: list[float], n: int) -> list[float]:
    k, out = 2 / (n + 1), [xs[0]]
    for x in xs[1:]:
        out.append(out[-1] + k * (x - out[-1]))
    return out


def _rsi(closes: list[float], n: int) -> float | None:
    if len(closes) <= n:
        return None
    gains = losses = 0.0
    for a, b in zip(closes[-n - 1 : -1], closes[-n:], strict=True):
        gains, losses = gains + max(b - a, 0.0), losses + max(a - b, 0.0)
    if losses == 0:
        return 100.0
    return 100 - 100 / (1 + gains / losses)


def setup_check(bars: list[Bar]) -> dict[str, str]:
    """
    Per side, "ok" when volume, RSI and momentum confirm a new trade that way, else what fails.

    Volume: the last completed bar trades at least its 20-bar average. RSI(14): 50-75 for a
    long, 25-50 for a short. Momentum: the MACD (12/26/9) histogram is on the side's side of
    zero and moving that way.

    Args:
        bars (list[Bar]): Completed candles of the decision timeframe, oldest first.

    Returns:
        dict[str, str]: ``{"long": ..., "short": ...}``.
    """
    closes = [float(b.close) for b in bars]
    if len(bars) < 40:
        return {"long": "too few bars", "short": "too few bars"}
    vols = [float(b.volume) for b in bars[-VOLUME_BARS - 1 : -1]]
    avg = sum(vols) / len(vols)
    vol_ok = avg > 0 and Decimal(str(float(bars[-1].volume) / avg)) >= MIN_VOLUME_RATIO
    r = _rsi(closes, RSI_BARS)
    macd = [f - s for f, s in zip(_ema(closes, 12), _ema(closes, 26), strict=True)]
    hist = [m - s for m, s in zip(macd, _ema(macd, 9), strict=True)]
    out: dict[str, str] = {}
    for side, (lo, hi), sign in (("long", RSI_LONG, 1), ("short", RSI_SHORT, -1)):
        missing = []
        if not vol_ok:
            missing.append("volume below its 20-bar average")
        if r is None or not lo <= Decimal(str(r)) <= hi:
            missing.append(f"RSI {'?' if r is None else round(r, 1)} outside {lo}-{hi}")
        if not (hist[-1] * sign > 0 and (hist[-1] - hist[-2]) * sign > 0):
            missing.append("momentum (MACD histogram) not with this side")
        out[side] = "ok" if not missing else "; ".join(missing)
    return out


def refusal(acct: PaperPerpsAccount, side: str | None, kind: str, q_side: str, market: str,
            fills: dict[str, Decimal], setups: dict[str, dict[str, str]],
            exited: set[str]) -> str | None:  # fmt: skip
    """Why an ``open`` call may not be applied, or None when it is allowed."""
    if acct.params.ai_authority != "full":
        return "open needs ai_authority: full"
    if market not in fills:
        return "no price to act at"
    if side is None:
        return "open needs side"
    if kind == "entry" and side == q_side:
        return "the rule opens this side already: answer hold"
    if market in exited:
        return "no quick flip: this coin was closed this bar"
    check = setups.get(market, {}).get(side, "no setup check")
    if check != "ok":
        return f"setup not confirmed: {check}"
    return None


def do(acct: PaperPerpsAccount, side: str, market: str) -> PerpSide:
    """Apply an allowed ``open``: return the side the coin should now hold."""
    # Reason: a coin that waits for the next UTC day would refuse the open the AI chose.
    acct.stopped_today.discard(market)
    return PerpSide(side)


def keeps(acct: PaperPerpsAccount, meta: dict[str, Any], market: str) -> bool:
    """Whether the AI's steer holds ``market``'s open position against the rule (ADR-090)."""
    steer, held = (meta.get("ai_steer") or {}).get(market), acct.positions.get(market)
    return steer is not None and held is not None and held.side.value == steer["side"]


def apply_steer(
    acct: PaperPerpsAccount,
    meta: dict[str, Any],
    targets: dict[str, PerpSide | None],
    at: datetime,
) -> set[str]:
    """
    Point each steered coin's target at the AI's side; drop steers that have ended.

    Call after the AI step and before any position moves. Each ended steer is journaled
    as ``AI_STEER_ENDED``.

    Args:
        acct (PaperPerpsAccount): The account.
        meta (dict[str, Any]): The session's saved facts; ``ai_steer`` is updated in place.
        targets (dict[str, PerpSide | None]): The rule's side per market; changed in place.
        at (datetime): Event time.

    Returns:
        set[str]: Markets now steered by the AI.
    """
    state: dict[str, dict[str, Any]] = meta.get("ai_steer") or {}
    if acct.params.ai_authority != "full" or acct.params.ai_decisions != "act":
        meta.pop("ai_steer", None)
        return set()
    steered: set[str] = set()
    for m in list(state):
        side = PerpSide(state[m]["side"])
        held = acct.positions.get(m)
        why = None
        if m not in targets:
            why = "coin no longer traded"
        elif targets[m] == side:
            why = "the trend rule agrees now"
        elif state[m].get("opened") and (held is None or held.side != side):
            why = "the trade ended"
        if why is not None:
            acct._log(at, "AI_STEER_ENDED", market=m, side=side.value, why=why)
            state.pop(m)
            continue
        targets[m] = side
        steered.add(m)
    if state:
        meta["ai_steer"] = state
    else:
        meta.pop("ai_steer", None)
    return steered


def after_orders(acct: PaperPerpsAccount, meta: dict[str, Any], at: datetime) -> None:
    """Mark steers whose trade opened; drop (and journal) those whose open was refused."""
    state: dict[str, dict[str, Any]] = meta.get("ai_steer") or {}
    for m in list(state):
        side = PerpSide(state[m]["side"])
        held = acct.positions.get(m)
        if held is not None and held.side == side:
            state[m]["opened"] = True
        elif not state[m].get("opened"):
            acct._log(at, "AI_STEER_ENDED", market=m, side=side.value, why="open refused")
            state.pop(m)
            # Reason: do() lifted the day's wait for this open; it did not happen, so the
            # rule waits for the next UTC day as it would have.
            acct.stopped_today.add(m)
    if not state:
        meta.pop("ai_steer", None)


# ADR-087: each full-authority account and the rules-only copy it is graded against (the
# copy runs the same config without the AI step). Owner's card, 2026-12-17: authority is
# pulled back once the account's return trails its copy's by this many percentage points.
# ADR-089: every other AI-run account gets one too (the copies run inside each account's own
# container), and main-hybrid, which runs main's config, is graded against main's copy.
SHADOWS = {
    "main": "perps-main-rules",
    "degen": "perps-degen-rules",
    "main-hybrid": "perps-main-rules",
    "spot-perps": "perps-spot-perps-rules",
    "main-500": "perps-main-500-rules",
    "degen-500": "perps-degen-500-rules",
    "spot-perps-500": "perps-spot-perps-500-rules",
}
MAX_LAG_PTS = Decimal(5)


def _equity(meta: dict[str, Any]) -> Decimal | None:
    raw = meta.get("equity_usd")
    try:
        return None if raw is None else Decimal(str(raw))
    except ArithmeticError:  # Reason: decimal.InvalidOperation; a bad file changes nothing.
        return None


def _same_bar(
    meta: dict[str, Any], account: str, state_dir: Path
) -> tuple[Decimal, Decimal] | None:
    """The account's and its copy's equity on the same bar, or None when not comparable."""
    stem = SHADOWS.get(account)
    own = _equity(meta)
    if stem is None or own is None or own <= 0:
        return None
    try:
        shadow_meta = json.loads((state_dir / f"{stem}.json").read_text(encoding="utf-8"))["meta"]
        theirs = _equity(shadow_meta)
    except (OSError, ValueError, KeyError, TypeError):
        return None
    if theirs is None or theirs <= 0:
        return None
    if meta.get("last_bar") != shadow_meta.get("last_bar"):
        # Reason: compare equities of the same bar only; a copy that is a bar ahead or
        # behind would turn one big candle into a gap that is not real.
        return None
    return own, theirs


def _wall() -> datetime:
    return datetime.now(UTC)


def _returns(rec: dict[str, Any], own: Decimal, theirs: Decimal) -> tuple[Decimal, Decimal]:
    """Percent return of the account and of its copy since the baseline."""
    mine = (own / Decimal(rec["own_start"]) - 1) * 100
    return mine, (theirs / Decimal(rec["shadow_start"]) - 1) * 100


def gap_points(meta: dict[str, Any], account: str, state_dir: Path) -> Decimal | None:
    """Points the account is ahead (+) of its copy since the baseline, also after a pull-back."""
    rec = meta.get("ai_authority") or {}
    pair = _same_bar(meta, account, state_dir)
    if pair is None or "own_start" not in rec:
        return None
    mine, copy = _returns(rec, *pair)
    return mine - copy


def turn_on_command(account: str, before: str) -> str:
    """The Telegram command that lifts a pull-back from mode ``before`` (ADR-106)."""
    return f"/ai {account} {before}"


def guard(
    acct: PaperPerpsAccount, meta: dict[str, Any], account: str, state_dir: Path, at: datetime
) -> None:
    """
    Pull the AI back when the account trails its rules-only copy (ADR-087, ADR-089).

    The first time both equities are known, each is recorded as the baseline
    (``meta["ai_authority"]``). From then on, when the account's return since the baseline
    falls ``MAX_LAG_PTS`` points below the copy's, ``AI_AUTHORITY_REVOKED`` is journaled and
    for the rest of the run a full-authority account runs with the ADR-059/076 limits
    (``ai_authority`` None), and any other acting account in shadow (``ai_decisions``
    "shadow": it still asks and is graded, but changes nothing). A missing or unreadable
    copy changes nothing. Only an ``/ai`` command sent after it lifts it (ADR-106,
    ``ai_mode.sync``).
    """
    full = acct.params.ai_authority == "full"
    if not full and acct.params.ai_decisions != "act":
        return
    rec: dict[str, Any] = meta.setdefault("ai_authority", {})
    if rec.get("revoked"):
        _pull_back(acct, rec.get("to", "act"))
        return
    pair = _same_bar(meta, account, state_dir)
    if pair is None:
        return
    own, theirs = pair
    if "own_start" not in rec:
        rec.update(own_start=str(own), shadow_start=str(theirs), since=at.isoformat())
        acct._log(at, "AI_AUTHORITY_BASELINE", equity_usd=str(own), shadow_equity_usd=str(theirs))
        return
    mine, copy = _returns(rec, own, theirs)
    rec.update(last_own_pct=f"{mine:.2f}", last_shadow_pct=f"{copy:.2f}")
    if mine - copy <= -MAX_LAG_PTS:
        to = "act" if full else "shadow"
        # Reason: ``at`` is the cycle's start, and the models may have answered for minutes since;
        # a command sent meanwhile is still older than this pull-back (ADR-106).
        known = max(at, _wall())
        rec.update(revoked=True, revoked_at=at.isoformat(), known_at=known.isoformat(), to=to)
        acct._log(
            at,
            "AI_AUTHORITY_REVOKED",
            own_return_pct=f"{mine:.2f}",
            shadow_return_pct=f"{copy:.2f}",
            max_lag_pts=str(MAX_LAG_PTS),
            ai_now=to,
            turn_on=turn_on_command(account, acct.params.ai_authority or "limited"),
        )
        _pull_back(acct, to)


def _pull_back(acct: PaperPerpsAccount, to: str) -> None:
    """Full authority down to the ADR-059/076 limits ("act"), or acting down to "shadow"."""
    if to == "shadow":
        acct.params = dataclasses.replace(acct.params, ai_authority=None, ai_decisions="shadow")
    else:
        acct.params = dataclasses.replace(acct.params, ai_authority=None)
