"""The bot's side of one-tap trade approval (ADR-088). Paper only.

``propose`` turns an entry the account was about to open into a ``Proposal`` (with a dry run of
the account's own sizing, stop and ladder for the rundown); ``tend`` runs every minute and
opens, or drops, each pending proposal once the user taps, the price runs off, or the wait ends.
Nothing here can size a trade, change a stop or open anything the risk check refuses.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any

from .account_state import iso
from .approvals import (
    ApprovalSettings,
    ApprovalStore,
    Proposal,
    as_dict,
    due_outcome,
    expires,
    new_id,
    new_token,
    rundown,
)
from .math import PerpSide, price_text
from .simulator import PaperPerpsAccount


@dataclass
class Why:
    """What the AI said about one coin this bar (from its ``AI_DECISION`` journal line)."""

    confidence: int | None = None
    reason: str = ""


@dataclass
class Gate:
    """Approval for one account: its settings, its files and its bar length."""

    settings: ApprovalSettings
    store: ApprovalStore
    step: timedelta = timedelta(hours=1)
    made: list[Proposal] = field(default_factory=list)  # new this cycle, to notify
    decided: list[Proposal] = field(default_factory=list)  # decided at once (no wait)

    def __post_init__(self) -> None:
        """Fail closed when a proposal could outlive its bar."""
        if timedelta(minutes=self.settings.wait_minutes) >= self.step:
            raise ValueError("approval wait_minutes must be shorter than one bar")

    def wait_minutes(self) -> int:
        """The wait now (user's setting or config), kept under one bar."""
        cap = int(self.step / timedelta(minutes=1)) - 1
        return min(self.store.wait(self.settings), cap)


def _bar_end(p: Proposal, gate: Gate) -> datetime:
    """The end of the bar after the decision bar: no proposal fills from then on."""
    return datetime.fromisoformat(p.bar_close) + gate.step


def ai_reasons(events: list[dict[str, Any]]) -> dict[tuple[str, str], Why]:
    """
    The AI's confidence and reason per ``(coin, side)`` from this bar's ``AI_DECISION`` lines.

    Keyed by side so a ``hold`` about the position being closed on a flip is never read as a
    view on the new, opposite trade.
    """
    out: dict[tuple[str, str], Why] = {}
    for e in events:
        if e.get("event") != "AI_DECISION" or e.get("refused"):
            continue
        side = e.get("open_side") if e.get("action") == "open" else e.get("side")
        if e.get("action") not in ("hold", "open") or not side:
            continue
        conf = e.get("confidence")
        why = Why(conf if isinstance(conf, int) else None, e.get("reason") or "")
        out[(e["market"], str(side))] = why
    return out


def mid_bar_opens(meta: dict[str, Any], bar_open: datetime) -> set[str]:
    """
    Coins a tap opened after ``bar_open`` (inside the bar being marked); older ones are dropped.

    Args:
        meta (dict[str, Any]): The session's saved facts (``approval_opened``).
        bar_open (datetime): Open time of the bar being marked.

    Returns:
        set[str]: Coins to mark at the bar's close only.
    """
    rec: dict[str, str] = meta.get("approval_opened") or {}
    late = {m for m, at in rec.items() if datetime.fromisoformat(at) > bar_open}
    rec = {m: at for m, at in rec.items() if m in late}
    if rec:
        meta["approval_opened"] = rec
    else:
        meta.pop("approval_opened", None)
    return late


def propose(
    gate: Gate,
    acct: PaperPerpsAccount,
    account: str,
    market: str,
    side: PerpSide,
    fills: dict[str, Decimal],
    at: datetime,
    bar_close: datetime,
    step: timedelta,
    source: str,
    why: Why | None,
) -> Proposal | None:
    """
    Make a proposal for an entry the account is about to open, instead of opening it.

    A dry run on a copy of the account sizes it and places its stop and ladder; if the risk
    check refuses it, nothing is proposed and the refusal is journaled as usual.

    Args:
        gate (Gate): The account's approval.
        acct (PaperPerpsAccount): The account (not changed, except a refusal's journal line).
        account (str): Account name.
        market (str): Market.
        side (PerpSide): Side.
        fills (dict[str, Decimal]): Prices now.
        at (datetime): Wall time.
        bar_close (datetime): Close of the decision bar.
        step (timedelta): One bar.
        source (str): ``rule``, ``flip``, ``turn`` (ADR-089) or ``ai_open``.
        why (Why | None): The AI's words for this coin this bar.

    Returns:
        Proposal | None: The new proposal (also stored as pending), or None if refused.
    """
    dry = copy.deepcopy(acct)
    dry.events = []
    decision = dry.open(market, side, fills, at)
    if not decision.approved or market not in dry.positions:
        acct.events.extend(dry.events)  # Reason: the OPEN_REJECTED line, as without approval.
        return None
    pos = dry.positions[market]
    stop = pos.initial_stop if pos.initial_stop is not None else dry.stop_price(pos)
    tps = [t for i in range(3) if (t := dry.tp_price(pos, i)) is not None]
    risk = None if stop is None else abs(pos.entry_price - stop) / pos.entry_price * pos.size_usd
    score = acct.confidence.get(market)
    conf, src = (why.confidence, "ai") if why and why.confidence is not None else (None, None)
    if conf is None and score is not None:
        conf, src = int(round(score * 100)), "setup score"
    p = Proposal(
        id=new_id(market, at),
        account=account,
        market=market,
        side=side.value,
        created_at=iso(at),
        expires_at=iso(expires(at, gate.wait_minutes(), bar_close, step)),
        bar_close=iso(bar_close),
        price=price_text(fills[market]),
        token=new_token(),
        size_usd=str(pos.size_usd.quantize(Decimal("0.01"))),
        collateral_usd=str(pos.collateral_usd.quantize(Decimal("0.01"))),
        leverage=str(decision.proposal.leverage) if decision.proposal else None,
        stop_price=None if stop is None else price_text(stop),
        take_profits=[price_text(t) for t in tps],
        risk_usd=None if risk is None else str(risk.quantize(Decimal("0.01"))),
        confidence=conf,
        confidence_source=src,
        setup_score=None if score is None else f"{score:.2f}",
        source=source,
        reason=(why.reason if why else "")[:400],
    )
    pending, recent = gate.store.load()
    pending = [q for q in pending if q.market != market]  # one per coin
    pending.append(p)
    if not _saved(gate, acct, pending, recent, at):
        return None  # Reason: fail closed; an entry nobody can approve is not opened.
    gate.made.append(p)
    acct._log(at, "APPROVAL_PROPOSED", **as_dict(p))
    return p


def _saved(
    gate: Gate,
    acct: PaperPerpsAccount,
    pending: list[Proposal],
    recent: list[Proposal],
    at: datetime,
) -> bool:
    """
    Write the account's approval file; on failure journal ``APPROVAL_FAILED`` and go on.

    Reason: 2026-12-17 the folder was created by Docker as root and every cycle of
    main-hybrid failed on it; approval trouble must never stop the account's own cycle.
    """
    try:
        gate.store.save(pending, recent, gate.settings)
        return True
    except OSError as exc:
        acct._log(at, "APPROVAL_FAILED", error=f"{type(exc).__name__}: {exc}"[:300])
        return False


def expire_old(
    gate: Gate, acct: PaperPerpsAccount, meta: dict[str, Any], before: datetime, at: datetime
) -> None:
    """Drop proposals made for a bar that closed by ``before`` (a new bar decides afresh)."""
    pending, recent = gate.store.load()
    keep = []
    for p in pending:
        if datetime.fromisoformat(p.bar_close) <= before:
            _decide(gate, acct, p, "stale", at, note="a newer bar closed")
            _end_steer(acct, meta, p, at)
            recent.append(p)
        else:
            keep.append(p)
    if len(keep) != len(pending):
        _saved(gate, acct, keep, recent, at)


def tend(
    gate: Gate,
    acct: PaperPerpsAccount,
    meta: dict[str, Any],
    prices: dict[str, Decimal] | None,
    now: datetime,
    halted: bool,
) -> list[Proposal]:
    """
    Decide every pending proposal that is due; open the ones taken.

    Args:
        gate (Gate): The account's approval.
        acct (PaperPerpsAccount): The account.
        meta (dict[str, Any]): The session's saved facts (``ai_steer`` for AI opens).
        prices (dict[str, Decimal] | None): Latest price per market (None: unavailable).
        now (datetime): Wall time (UTC).
        halted (bool): Kill switch state.

    Returns:
        list[Proposal]: Proposals decided now.
    """
    pending, recent = gate.store.load()
    if not pending:
        return []
    threshold = gate.store.threshold(gate.settings)
    keep: list[Proposal] = []
    done: list[Proposal] = []
    for p in pending:
        tap = gate.store.answer(p)
        price = None if prices is None else prices.get(p.market)
        outcome = due_outcome(p, tap, now, price, gate.settings, threshold)
        if outcome is None and now >= _bar_end(p, gate):
            outcome = "stale"  # Reason: never fill in a bar after the next one has closed.
        if outcome is None:
            keep.append(p)
            continue
        if outcome in ("taken", "auto_taken") and now >= _bar_end(p, gate):
            outcome = "stale"
        if outcome in ("taken", "auto_taken"):
            assert prices is not None and price is not None
            outcome = _open(acct, meta, p, prices, now, halted) or outcome
        note = "" if outcome != "auto_skipped" else f"confidence below {threshold}"
        _decide(gate, acct, p, outcome, now, note=note, fill=price)
        if outcome not in ("taken", "auto_taken"):
            _end_steer(acct, meta, p, now)
        gate.store.forget_answer(p)
        done.append(p)
    if done:
        _saved(gate, acct, keep, recent + done, now)
    return done


def _open(
    acct: PaperPerpsAccount,
    meta: dict[str, Any],
    p: Proposal,
    prices: dict[str, Decimal],
    now: datetime,
    halted: bool,
) -> str | None:
    """Open a taken proposal; None when it opened, else ``stale`` or ``refused``."""
    m, side = p.market, PerpSide(p.side)
    clock = datetime.fromisoformat(p.bar_close)
    if not acct.may_open(m, clock) or set(acct.positions) - set(prices):
        return "stale"
    acct.halted = halted
    if p.setup_score is not None:
        # Reason: a range-sized account sizes by the score of the bar it was proposed on.
        acct.confidence[m] = Decimal(p.setup_score)
    decision = acct.open(m, side, prices, now)
    if not decision.approved or m not in acct.positions:
        return "refused"
    acct.cooldown_until.pop(m, None)
    meta.setdefault("approval_opened", {})[m] = iso(now)  # ADR-088: mark it from its fill on
    if p.source == "ai_open":
        # Reason: the AI's side holds until its trade ends, as without approval (ADR-087).
        meta.setdefault("ai_steer", {})[m] = {"side": p.side, "opened": True}
    return None


def _decide(
    gate: Gate,
    acct: PaperPerpsAccount,
    p: Proposal,
    outcome: str,
    at: datetime,
    note: str = "",
    fill: Decimal | None = None,
) -> None:
    p.outcome, p.decided_at = outcome, iso(at)
    if note:
        p.note = note
    if outcome in ("taken", "auto_taken") and fill is not None:
        p.fill_price = price_text(fill)
    acct._log(at, "APPROVAL_DECIDED", **as_dict(p))


def _end_steer(acct: PaperPerpsAccount, meta: dict[str, Any], p: Proposal, at: datetime) -> None:
    """An AI open that did not happen ends its steer, so the rule decides the coin again."""
    state = meta.get("ai_steer") or {}
    if p.source != "ai_open" or p.market not in state:
        return
    state.pop(p.market)
    acct._log(at, "AI_STEER_ENDED", market=p.market, side=p.side, why=f"proposal {p.outcome}")
    # Reason: the AI's open lifted the day's wait for this coin; it did not happen, so the
    # rule waits for the next UTC day as it would have (as after_orders does, ADR-087).
    acct.stopped_today.add(p.market)
    if not state:
        meta.pop("ai_steer", None)


def decide_now(
    gate: Gate,
    acct: PaperPerpsAccount,
    meta: dict[str, Any],
    fills: dict[str, Decimal],
    at: datetime,
) -> None:
    """
    No wait: decide this bar's proposals now by the confidence rule, at this bar's fills.

    Args:
        gate (Gate): The account's approval (``made`` moves to ``decided``).
        acct (PaperPerpsAccount): The account.
        meta (dict[str, Any]): The session's saved facts.
        fills (dict[str, Decimal]): This bar's fill prices.
        at (datetime): Wall time; every new proposal expires at it.
    """
    new = {p.id for p in gate.made}
    done = tend(gate, acct, meta, fills, at, acct.halted)
    ids = {p.id for p in done}
    # Reason: this opens where a normal order does, at the bar's start, so its first bar is
    # marked on the full high and low (stop, take-profits), not from a fill partway through it.
    opened = meta.get("approval_opened") or {}
    for p in done:
        if p.id in new and p.outcome == "auto_taken":
            opened.pop(p.market, None)
    if not opened:
        meta.pop("approval_opened", None)
    gate.decided.extend(done)
    gate.made = [p for p in gate.made if p.id not in ids]


def announce(gate: Gate, rich: Any | None, plain: Any) -> None:
    """
    Send each new proposal with its rundown.

    Args:
        gate (Gate): The account's approval (``made`` is emptied).
        rich (Callable[[Proposal, str], None] | None): Sender with Take/Skip buttons.
        plain (Callable[[str], None]): Plain sender, used when there is no rich one.
    """
    threshold = gate.store.threshold(gate.settings)
    for p in gate.decided:
        plain(decided_text(p, threshold))
    gate.decided = []
    for p in gate.made:
        text = rundown(p, threshold)
        if rich is not None:
            rich(p, text)
        else:
            plain(f"trade proposed: {text}")
    gate.made = []


def decided_text(p: Proposal, threshold: int) -> str:
    """What a no-wait proposal became, for the notification (ADR-088, owner 2026-12-18)."""
    head = rundown(p, threshold).splitlines()
    low = "no AI confidence" if p.confidence is None else f"confidence {p.confidence}"
    verdict = {
        "auto_taken": f"OPENED: confidence {p.confidence} >= {threshold}",
        "auto_skipped": f"SKIPPED: {low} (needs {threshold})",
    }.get(p.outcome or "", f"{(p.outcome or 'undecided').upper()} {p.note}".strip())
    body = [line for line in head[1:] if not line.startswith("No answer by")]
    return "\n".join([f"{head[0]} -> {verdict}", *body])
