"""AI trade decisions inside the paper perps cycle (ADR-059, UD-36). Paper only.

Once per new bar, before the signal moves any position, a free model looks at the account's
open positions and the coins about to open, and may answer for each:

* ``take_profit`` (close part or all of a winning position now),
* ``tighten_stop`` (move the stop closer to the price),
* ``close`` (exit now, winning or losing),
* ``skip`` (do not open the entry the trend rule is about to make),
* ``enter`` (let a coin re-enter today after a winning exit, when the trend rule still
  points that way; without it such a coin waits for the next UTC day, as before),
* ``hold``.

With ``ai_authority: full`` (ADR-087) it may also cut at any R and ``open`` on a confirmed
setup; see ``ai_authority``. The owner switches each account's authority in ``ai_mode``.

Deterministic code has the last word (CLAUDE.md): every answer is checked here and only
actions that lower or keep risk are applied. The model can never open a position the rule
does not want, choose a size, widen or remove a stop, or touch the take-profit ladder. Any
failure (no key, outage, bad answer, budget used up) means no action: the account runs on
its rules alone, exactly as before. ``shadow`` mode asks and journals but changes nothing.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import datetime
from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from . import ai_authority, ai_lessons, ai_pairing, ai_ta, entry_review, position_check, rule_basis
from .backtest import Bar
from .math import PerpSide, fee_usd, pnl_usd
from .risk import contract_fits
from .simulator import PaperPerpsAccount

HUNDRED = Decimal(100)
# Reason: a stop placed closer than this to the price would fire on the next tick's noise.
MIN_STOP_GAP = Decimal("0.002")
MODES = ("shadow", "act")


class PanelSettings(BaseModel):
    """``ai_trade_decisions.panel`` in ``configs/assistant.yaml`` (not risk values)."""

    model_config = ConfigDict(extra="forbid")

    enabled: bool = False
    # "acting": challenger and orchestrator only when the decider wants to act; "always".
    panel_on: Literal["acting", "always"] = "acting"
    challenger_models: list[str] = Field(default_factory=list, max_length=3)
    orchestrator_models: list[str] = Field(default_factory=list, max_length=3)
    macro_models: list[str] = Field(default_factory=list, max_length=3)
    macro_every_hours: int = Field(default=4, ge=1, le=48)
    # ADR-083: the technical analyst (shadow: journaled and graded only; advise: shown).
    ta_analyst: ai_ta.TaSettings = Field(default_factory=ai_ta.TaSettings)


class AiTradeDecisions(BaseModel):
    """``ai_trade_decisions`` in ``configs/assistant.yaml``: model settings, not risk values."""

    model_config = ConfigDict(extra="forbid")

    models: list[str] = Field(default_factory=list, max_length=3)
    base_url: str = Field(default="https://openrouter.ai/api/v1", pattern=r"^https://")
    max_tokens: int = Field(default=3000, ge=512, le=32000)
    reasoning_effort: Literal["low", "medium", "high"] = "low"
    retries: int = Field(default=1, ge=0, le=2)
    timeout_s: int = Field(default=90, ge=10, le=300)
    # Requests a day per account (failed ones count). Free OpenRouter accounts share 50 a
    # day with the trade reviews; 1,000 after a one-time credit purchase.
    daily_call_budget: dict[str, int] = Field(default_factory=dict)
    # Ask about an open position once it is this many R in profit (R = entry to first stop).
    ask_from_r: Decimal = Field(default=Decimal(1), ge=0, le=20)
    # ADR-076: a position below this many R is shown for context only and may only be held;
    # the rules (stop, ladder) manage it. None lets the model act on every position.
    act_from_r: Decimal | None = Field(default=None, ge=0, le=20)
    candles: int = Field(default=24, ge=6, le=96)
    # ADR-060: each allowed call is graded this many bars later and the model sees its record.
    follow_bars: int = Field(default=6, ge=1, le=48)
    # ADR-070: when set, the grade waits this many hours whatever the bar length (24 -> 24
    # bars on 1h, 6 on 4h); replaces ``follow_bars``.
    follow_hours: int | None = Field(default=None, ge=1, le=192)

    def bars_to_follow(self, timeframe: str) -> int:
        """Bars a call waits before it is graded, on this timeframe."""
        if self.follow_hours is None:
            return self.follow_bars
        hours = {"1h": 1, "4h": 4}.get(timeframe)
        if hours is None:
            return self.follow_bars
        return max(1, self.follow_hours // hours)

    # ADR-061: challenger, macro analyst and orchestrator behind the decider.
    panel: PanelSettings = Field(default_factory=PanelSettings)


class AiCall(BaseModel):
    """The model's answer for one coin."""

    market: str
    action: Literal["hold", "take_profit", "tighten_stop", "close", "enter", "skip", "open"]
    # ADR-087: the side for ``open`` (full authority only).
    side: Literal["long", "short"] | None = None
    close_pct: Decimal | None = Field(default=None, ge=10, le=100)
    stop_price: Decimal | None = Field(default=None, gt=0)
    # ADR-082: why an entry is skipped; ``trend`` is refused (the rule owns the direction).
    skip_basis: entry_review.SkipBasis | None = None
    reason: str = Field(default="", max_length=400)
    # ADR-088: 0-100 that the trade it lets open (entry hold, open) reaches TP1 before its
    # stop. On an account with one-tap approval it decides an unanswered proposal.
    confidence: int | None = None

    @field_validator("confidence", mode="before")
    @classmethod
    def _confidence(cls, v: object) -> object:
        # Reason: an odd value must not void the whole answer; out of range counts as none.
        try:
            n = round(float(v))  # type: ignore[arg-type]
        except (TypeError, ValueError, OverflowError):
            return None
        return n if 0 <= n <= 100 else None

    @field_validator("skip_basis", mode="before")
    @classmethod
    def _known_basis(cls, v: object) -> object:
        # Reason: one odd word from a free model must not void the whole answer (its exits
        # too); an unknown basis is treated as none and the reason check still applies.
        return v if v in entry_review.BASES else None


class AiAnswer(BaseModel):
    """Every call of one request."""

    calls: list[AiCall] = Field(default_factory=list, max_length=20)


# ADR-097: the prompt is shared by every account; one without a ladder gets this fact.
NO_LADDER = """This account has NO take-profit ladder, on purpose (none tried clearly helped it
in replays). No TP will ever fill. On their own, only the stop and a change of the rule's
signal close a trade; banking part of one, or closing it earlier, is up to you where you may
act. So never give the ladder or a next TP as a reason to hold; judge each winner you may act
on by its own evidence. This is no reason to bank more often: holding a healthy trend is still
right. For `confidence`, read "reaches TP1" as "gets 2R in profit"."""

# (system prompt, payload) -> (answer or None, model, requests made, why skipped)
Ask = Callable[[str, dict[str, Any]], tuple[AiAnswer | None, str, int, str]]

SYSTEM = (
    """You manage the exits and re-entries of a PAPER crypto perpetuals account (no real
money). A fixed trend rule (50/200-bar averages, 10/30 while ranging) picks the direction;
every trade has a stop-loss, and a take-profit ladder (TP1/TP2/TP3 at the R multiples given;
R is the distance from entry to the first stop) unless the facts carry `no_ladder`: then
follow that note wherever these instructions mention the ladder or a TP. The owner
wants gains secured and more trades, but a few big trend winners make most of the profit, so
do not cut a healthy trend for no reason.

For every coin in `questions` answer one call:
- open positions: hold | take_profit (close_pct 10-100 of what is left) | tighten_stop
  (stop_price between the current stop and the price) | close
- `entry` coins (the rule will open this side now): hold (let it open) | skip (with
  skip_basis; see ENTRY QUESTIONS below)
- `reentry` coins (a winning trade ended today; the rule still points this way): enter |
  hold (wait for the next UTC day)
Unless `your_authority` in the facts says otherwise, you cannot open anything else, size a
trade, widen a stop or change the ladder; such calls are ignored. Give a short concrete
reason from the numbers (momentum, distance to the next TP, giveback from the best price,
volatility).
`now_utc` is the current time. `intel` and `macro` can be hours older: count the time to an event
from `now_utc`, never from their dates. A scheduled event before `now_utc` has already happened (one
listed with only a date may still be ahead).
`ta_read`, when present, is a technical analyst's advisory read per coin: weigh it like any
other fact; it never allows a bigger position or a looser stop.
If `your_track_record` is present, it grades your own past calls against what the price did
next: lean toward the kinds of call that have been right and away from those that have not.
Calls of one bar that one market move decided count once. Learn from it; do not repeat a
call pattern that keeps being graded wrong.
`times_you_banked` says how often you already took part of a position. Once you have
banked part, let the ladder and the stop manage the rest unless the trade has clearly
turned; many small banks shrink the runner that the trend pays on.
RE-CHECK EVERY OPEN TRADE (owner): do not just wait for the stop. Each position carries
`position_check`: the setup it opened on (`entry`: sizing confidence and setup_check), the same
volume/RSI/momentum check `now` with and against the trade, `volume_against_vs_with` (volume of
the last candles that closed against the trade over those that closed with it), and `flags`,
which are warnings to look closer, not a verdict. Two or more are up a third of the time a trade
is held, and in replays of 2020-2026 those trades did as well over the next day as the others;
closing on them cost far more than holding (EXP-2026-048). So never give flags alone as the reason
to close: name what else shows that the trend has turned. In a trade that is ahead they can
support banking part or tightening the stop, which gives up some return for a smaller loss.
A coin listed twice (`position` and `entry`) is flipping: the rule closes that position on
this bar. Answer both, in the order listed: hold for the position, then judge the
`entry` on its own.
A position with `may_act: false` is shown so you see the whole account; answer hold for it:
its stop and ladder manage it, and any other call on it is ignored.
CONFIDENCE: for every `entry` coin you let open (hold) and every `open`, also give
`confidence`, a whole number 0-100: how likely this trade reaches TP1 before its stop, from
the facts. Be calibrated (50 is a coin flip; most setups are 40-70). On some accounts the
owner approves each trade by hand, and when the owner does not answer in time this number
decides whether the trade happens.

"""
    + rule_basis.PROMPT
    + "\n\n"
    + entry_review.PROMPT
)


@dataclass
class Question:
    """What one coin is asked about."""

    market: str
    kind: Literal["position", "entry", "reentry", "flat"]
    side: PerpSide
    # ADR-076: False for a position below ``act_from_r``: context only, hold is the only call.
    may_act: bool = True


def r_unit(acct: PaperPerpsAccount, m: str) -> Decimal | None:
    """
    One R of ``m``'s position: entry to its first stop, or to the configured stop's distance
    when the account has no ladder (spot-perps keeps no first stop); None without a stop.
    """
    p = acct.positions[m]
    first = p.initial_stop
    if first is None:
        # Reason: without a ladder nothing records the first stop, but the configured stop's
        # distance is a fair R (ADR-060). Read it without the moved stop: once the AI had
        # tightened one, R was lost and it was no longer asked about its winner (ADR-096).
        first = acct.stop_price(replace(p, moved_stop=None))
    if first is None or first == p.entry_price:
        return None
    return abs(p.entry_price - first)


def r_now(acct: PaperPerpsAccount, m: str, price: Decimal) -> Decimal | None:
    """Open profit of ``m``'s position in R at ``price`` (None without a stop)."""
    p, unit = acct.positions[m], r_unit(acct, m)
    if unit is None:
        return None
    sign = Decimal(1) if p.side == PerpSide.LONG else Decimal(-1)
    return (price - p.entry_price) * sign / unit


def questions(
    acct: PaperPerpsAccount,
    targets: dict[str, PerpSide | None],
    fills: dict[str, Decimal],
    ask_from_r: Decimal,
    clock: datetime,
    act_from_r: Decimal | None = None,
    full: bool = False,
    exits: bool = False,
) -> list[Question]:
    """
    The coins worth a question this bar; empty when nothing needs the model.

    A position is asked about once it is ``ask_from_r`` R in profit. When anything is
    asked, every open position is included so the model sees the whole account; with
    ``act_from_r`` set, one below that many R comes with ``may_act`` False (ADR-076).
    With ``full`` (ADR-087) every bar is asked, every position may be acted on, and each
    coin with no position and no entry due comes as a ``flat`` question. With ``exits``
    (ADR-106) every bar with an open position is asked, every position may be acted on, and
    a re-entry is not asked about. A coin without a
    position that the account is too small to open is never asked about (ADR-095).
    """
    entries: list[Question] = []
    trigger = False
    equity = acct.equity(fills)
    too_small = {
        m
        for m in targets
        if m not in acct.positions
        and m in fills
        and not contract_fits(acct.params, equity, m, fills[m])
    }
    for m, side in targets.items():
        held = acct.positions.get(m)
        if side is None or (held is not None and held.side == side):
            continue
        if m in too_small:  # Reason: the risk check refuses it whatever the model says.
            continue
        waiting = m in acct.stopped_today or clock < acct.cooldown_until.get(m, clock)
        if not waiting:
            entries.append(Question(m, "entry", side))
        elif not exits and m in acct.won_today and m in acct.stopped_today and held is None:
            entries.append(Question(m, "reentry", side))
    for m in acct.positions:
        r = r_now(acct, m, fills[m])
        if exits or (r is not None and r >= ask_from_r):
            trigger = True
    if not trigger and not entries and not full:
        return []
    held_q = []
    for m, p in acct.positions.items():
        r = r_now(acct, m, fills[m])
        # Reason: Dec 14-15 calls on positions near break-even (asked only because another
        # coin triggered) tightened stops into noise and cut trades the rules kept (ADR-076).
        # Full authority (ADR-087) lifts that limit; the shadow account measures the cost.
        may_act = full or exits or act_from_r is None or r is None or r >= act_from_r
        held_q.append(Question(m, "position", p.side, may_act))
    flat_q = []
    if full:
        asked = {q.market for q in entries}
        for m, side in targets.items():
            if m in acct.positions or m in asked or m not in fills or m in too_small:
                continue
            flat_q.append(Question(m, "flat", side if side is not None else PerpSide.LONG))
    return [*held_q, *entries, *flat_q]


def _at(e: dict[str, Any]) -> datetime | None:
    raw = e.get("at_utc")
    if isinstance(raw, datetime):
        return raw
    try:
        return datetime.fromisoformat(str(raw))
    except ValueError:
        return None


def _num(x: Decimal) -> float:
    return float(f"{x:.6g}")


def payload(
    acct: PaperPerpsAccount,
    qs: list[Question],
    fills: dict[str, Decimal],
    bars: dict[str, list[Bar]],
    trend_closes: dict[str, list[Decimal]],
    candles: int,
    timeframe: str,
    now: datetime,
) -> dict[str, Any]:
    """The facts the model gets: per coin its position or entry, recent bars and trend."""
    ladder = acct.params.take_profits or ()
    out: list[dict[str, Any]] = []
    for q in qs:
        m, px = q.market, fills[q.market]
        tc = trend_closes.get(m, [])
        item: dict[str, Any] = {
            "market": m,
            "kind": q.kind,
            "side": q.side.value,
            "price": _num(px),
            "trend_sma50": _num(sum(tc[-50:], Decimal(0)) / 50) if len(tc) >= 50 else None,
            "trend_sma200": _num(sum(tc[-200:], Decimal(0)) / 200) if len(tc) >= 200 else None,
            **rule_basis.price_vs(px, tc),
            "rule": rule_basis.facts(tc),  # ADR-101: which averages chose the side
            "daily_move_pct": _num(acct.daily_moves[m] * HUNDRED)
            if m in acct.daily_moves
            else None,
            f"last_{timeframe}_bars_ohlc": [
                [_num(b.open), _num(b.high), _num(b.low), _num(b.close)] for b in bars[m][-candles:]
            ],
        }
        p = acct.positions.get(m)
        if q.kind == "position" and p is not None:
            item["may_act"] = q.may_act
            stop = acct.stop_price(p)
            r = r_now(acct, m, px)
            item.update(
                entry=_num(p.entry_price),
                stop=None if stop is None else _num(stop),
                first_stop=None if p.initial_stop is None else _num(p.initial_stop),
                r_now=None if r is None else _num(r),
                tps_hit=p.tps_hit,
                next_tp=None
                if p.tps_hit >= len(ladder)
                else _num(acct.tp_price(p, p.tps_hit) or Decimal(0)),
                hours_open=round((now - p.opened_at).total_seconds() / 3600, 1),
                times_you_banked=p.ai_banks,
                realized_so_far_usd=_num(p.realized_usd),
                open_pnl_usd=_num(pnl_usd(p.side, p.size_usd, p.entry_price, px)),
            )
        out.append(item)
    extra: dict[str, Any] = {}
    if acct.params.ai_authority == "full":
        extra["your_authority"] = ai_authority.PROMPT
    elif acct.params.ai_authority == "exits":
        extra["your_authority"] = ai_authority.EXITS_PROMPT
    if not ladder:
        extra["no_ladder"] = NO_LADDER
    return {
        **extra,
        "ladder_r": [_num(r) for r, _ in ladder],
        "equity_usd": _num(acct.equity(fills)),
        "questions": out,
    }


def apply(
    acct: PaperPerpsAccount,
    answer: AiAnswer,
    qs: list[Question],
    fills: dict[str, Decimal],
    now: datetime,
    clock: datetime,
    mode: str,
    model: str,
    steer: dict[str, PerpSide] | None = None,
    setups: dict[str, dict[str, str]] | None = None,
    exited: set[str] | None = None,
) -> set[str]:
    """
    Check every call, apply the allowed ones (``act``), journal each; return skipped entries.

    ``open`` (ADR-087) records the side it wants in ``steer``; the session points the coin's
    target there before the rule moves any position. It needs that side "ok" in ``setups``
    and the coin not in ``exited`` (closed this bar).

    Args:
        acct (PaperPerpsAccount): The account.
        answer (AiAnswer): The model's answer.
        qs (list[Question]): What was asked.
        fills (dict[str, Decimal]): Fill prices for this decision.
        now (datetime): Event time.
        clock (datetime): The decision bar's close.
        mode (str): ``shadow`` (journal only) or ``act``.
        model (str): Model that answered (journaled).

    Returns:
        set[str]: Coins whose entry the model skipped (only in ``act`` mode).
    """
    skipped: set[str] = set()
    for c, q, why in ai_pairing.pair(answer.calls, qs):
        why = why or _refuse(acct, c, q, fills, setups, exited)
        held = acct.positions.get(c.market)
        # Reason: R is read before the call can close the position; the grade needs it.
        unit = None if held is None else r_unit(acct, c.market)
        done = why is None and mode == "act" and c.action != "hold"
        if done:
            assert q is not None
            _do(acct, c, q, fills, now, clock, skipped, steer)
        extra: dict[str, Any] = {}
        if done and c.action == "take_profit" and c.stop_price and c.market in acct.positions:
            # Reason: "bank half and move the stop to breakeven" is one answer; the stop used to
            # be dropped without a word (ADR-108). The bank stands even if the stop may not move.
            stop_why = _stop_refusal(acct, c, fills)
            if stop_why is None:
                acct.positions[c.market].moved_stop = c.stop_price
            extra = {"stop_moved": stop_why is None, "stop_refused": stop_why}
        acct._log(
            now,
            "AI_DECISION",
            market=c.market,
            action=c.action,
            close_pct=None if c.close_pct is None else str(c.close_pct),
            stop_price=None if c.stop_price is None else str(c.stop_price),
            skip_basis=c.skip_basis,
            applied=done,
            refused=why,
            mode=mode,
            model=model,
            reason=c.reason,
            # Reason: an open is graded on the side the AI chose, not the question's (ADR-087).
            side=c.side if c.action == "open" and c.side else (None if q is None else q.side.value),
            open_side=c.side,
            price=None if c.market not in fills else str(fills[c.market]),
            r_unit=None if unit is None else str(unit),
            confidence=c.confidence,
            **extra,
        )
    return skipped


def _refuse(
    acct: PaperPerpsAccount,
    c: AiCall,
    q: Question | None,
    fills: dict[str, Decimal],
    setups: dict[str, dict[str, str]] | None = None,
    exited: set[str] | None = None,
) -> str | None:
    """Why a call may not be applied, or None when it is allowed."""
    if q is None:
        return "coin was not asked about"
    allowed = ai_pairing.ALLOWED[q.kind]
    if acct.params.ai_authority == "full":
        allowed = allowed | {"entry": {"open"}, "flat": {"open"}}.get(q.kind, set())
    elif acct.params.ai_authority == "exits":
        allowed = allowed - {"enter"}
    if c.action not in allowed:
        return f"{c.action} is not allowed for a {q.kind} question"
    if c.action == "skip":
        why = entry_review.skip_refusal(q.side.value, c.skip_basis, c.reason)
        if why is not None:
            return why
    if not q.may_act and c.action != "hold":
        return "position is below act_from_r: its stop and ladder manage it (ADR-076)"
    if c.action == "open":
        why = ai_authority.refusal(
            acct, c.side, q.kind, q.side.value, c.market, fills, setups or {}, exited or set()
        )
        if why is not None:
            return why
    p = acct.positions.get(c.market)
    if q.kind == "position" and p is None:
        return "position already closed"
    if c.action == "take_profit":
        assert p is not None
        if c.close_pct is None:
            return "take_profit needs close_pct"
        if (r := r_now(acct, c.market, fills[c.market])) is None or r <= 0:
            return "take_profit only on a winning position"
    if c.action == "tighten_stop":
        return _stop_refusal(acct, c, fills)
    return None


def _stop_refusal(acct: PaperPerpsAccount, c: AiCall, fills: dict[str, Decimal]) -> str | None:
    """Why the call's ``stop_price`` may not become the open position's stop, or None."""
    p = acct.positions[c.market]
    old, px = acct.stop_price(p), fills[c.market]
    sign = Decimal(1) if p.side == PerpSide.LONG else Decimal(-1)
    if c.stop_price is None or old is None:
        return "tighten_stop needs stop_price and a current stop"
    if (c.stop_price - old) * sign <= 0:
        return "new stop is not tighter than the current one"
    if (px - c.stop_price) * sign < px * MIN_STOP_GAP:
        return "new stop is at or past the price"
    return None


def _do(
    acct: PaperPerpsAccount,
    c: AiCall,
    q: Question,
    fills: dict[str, Decimal],
    now: datetime,
    clock: datetime,
    skipped: set[str],
    steer: dict[str, PerpSide] | None = None,
) -> None:
    """Apply one allowed call."""
    m = c.market
    if c.action == "open":
        assert c.side is not None
        want = ai_authority.do(acct, c.side, m)
        if steer is not None:
            steer[m] = want
        return
    if c.action == "skip":
        skipped.add(m)
    elif c.action == "enter":
        acct.stopped_today.discard(m)
    elif c.action == "tighten_stop":
        acct.positions[m].moved_stop = c.stop_price
    elif c.action == "close" or (c.action == "take_profit" and c.close_pct == HUNDRED):
        p = acct.positions[m]
        px = fills[m]
        net = (
            p.realized_usd
            + pnl_usd(p.side, p.size_usd, p.entry_price, px)
            - fee_usd(p.size_usd, acct.params.close_fee_bps)
            - p.borrow_fees_usd
        )
        reason = "AI_TAKE_PROFIT" if c.action == "take_profit" else "AI_EXIT"
        acct.close(m, fills, now, reason=reason, clock=clock)
        acct.stopped_today.add(m)
        if net > 0:
            acct.won_today.add(m)
    elif c.action == "take_profit":
        assert c.close_pct is not None
        acct._close_part(m, c.close_pct / HUNDRED, fills[m], now, "AI")
        if m in acct.positions:
            acct.positions[m].ai_banks += 1


def step(
    acct: PaperPerpsAccount,
    ask: Ask,
    cfg: AiTradeDecisions,
    mode: str,
    account: str,
    targets: dict[str, PerpSide | None],
    fills: dict[str, Decimal],
    bars: dict[str, list[Bar]],
    trend_closes: dict[str, list[Decimal]],
    timeframe: str,
    now: datetime,
    clock: datetime,
    meta: dict[str, Any],
    ta: ai_ta.TaAnalyst | None = None,
) -> set[str]:
    """
    One AI step for the newest bar; returns the coins whose entry is skipped.

    The daily request count is kept in ``meta["ai_calls"]`` (``{"day", "calls"}``); the TA
    analyst's requests (ADR-083) count against the same budget. Any failure journals
    ``AI_DECISION_SKIPPED`` (or ``TA_READ_SKIPPED``) and changes nothing.
    """
    if mode not in MODES:
        return set()
    follow = cfg.bars_to_follow(timeframe)
    ai_lessons.grade_due(acct, meta, bars, follow, now)
    ai_ta.safe_grade_due(acct, meta, bars, follow, now)  # ADR-083; no request
    full = mode == "act" and acct.params.ai_authority == "full"
    exits = mode == "act" and acct.params.ai_authority == "exits"  # ADR-106
    qs = questions(acct, targets, fills, cfg.ask_from_r, clock, cfg.act_from_r, full, exits)
    if full:  # Reason: a position the AI steered stays open, so it is not a flip (ADR-090).
        qs = [q for q in qs if q.kind != "entry" or not ai_authority.keeps(acct, meta, q.market)]
    ta_cfg = cfg.panel.ta_analyst
    day = clock.date().isoformat()
    used = meta.get("ai_calls") or {}
    calls = int(used.get("calls", 0)) if used.get("day") == day else 0
    budget = cfg.daily_call_budget.get(account, 0)
    room = calls < budget * ai_ta.BUDGET_SHARE  # Reason: last fifth stays the decider's

    run_ta = ta is not None and ta_cfg.mode != "off" and room and (bool(qs) or ta_cfg.every_bar)
    ta_read = None
    if run_ta and ta is not None:
        ta_read, n_ta = ai_ta.step(acct, ta, ta_cfg.mode, meta, bars, follow, timeframe, now)
        calls += n_ta
        meta["ai_calls"] = {"day": day, "calls": calls}
    if not qs:
        return set()
    if calls >= budget:
        acct._log(now, "AI_DECISION_SKIPPED", reason=f"daily budget of {budget} used")
        return set()
    body = payload(acct, qs, fills, bars, trend_closes, cfg.candles, timeframe, now)
    setups: dict[str, dict[str, str]] = {}
    exited: set[str] = set()
    if full:
        # ADR-087: what a reposition needs (volume, RSI, momentum) and no quick flips.
        setups = {m: ai_authority.setup_check(bars[m]) for m in fills if bars.get(m)}
        bar_open = min((b[-1].open_time_utc for b in bars.values() if b), default=clock)
        exited = {
            e["market"]
            for e in acct.events
            if e.get("event") == "CLOSED" and (t := _at(e)) is not None and t >= bar_open
        }
        for item in body["questions"]:
            item["setup_check"] = setups.get(item["market"])
    for item in body["questions"]:
        if item["kind"] == "position":  # ADR-089: re-check against the entry and the market now
            item["position_check"] = position_check.facts(
                meta, item["market"], PerpSide(item["side"]), bars
            )
    if ta_read is not None:
        body["ta_read"] = ta_read
    if (record := ai_lessons.track_record(meta, follow, timeframe)) is not None:
        body["your_track_record"] = record
    try:
        answer, model, n, why = ask(SYSTEM, body)
    except Exception as exc:  # noqa: BLE001 - the rules keep running whatever the model does
        answer, model, n, why = None, "?", 1, f"{type(exc).__name__}: {str(exc)[:200]}"
    meta["ai_calls"] = {"day": day, "calls": calls + max(n, 1)}
    if answer is None:
        acct._log(now, "AI_DECISION_SKIPPED", reason=why or "no answer", model=model)
        return set()
    first = len(acct.events)
    steer: dict[str, PerpSide] = {}
    skipped = apply(acct, answer, qs, fills, now, clock, mode, model, steer, setups, exited)
    if steer:
        saved = meta.setdefault("ai_steer", {})
        for m, side in steer.items():
            saved[m] = {"side": side.value, "opened": False}
    for e in acct.events[first:]:
        if e["event"] == "AI_DECISION" and bars.get(e["market"]):
            ai_lessons.remember(meta, e, bars[e["market"]][-1].open_time_utc)
    return skipped
