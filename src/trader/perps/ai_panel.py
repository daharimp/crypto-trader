"""A four-AI panel behind the AI step (ADR-061). Paper only.

1. **Decider**: the ADR-059 model proposes a call per coin.
2. **Challenger**: a second model argues against every call that would act (anything but
   ``hold``), from the same facts.
3. **Macro analyst**: a third model reads free world and crypto news (GDELT headlines and the
   Crypto Fear & Greed index, no key needed) at most every ``macro_every_hours`` and writes a
   short view that is cached on disk and shared by every account.
4. **Orchestrator**: a fourth model weighs the proposal, the objections and the macro view and
   gives the final calls.

The final answer goes through the same code checks as before (``ai_decisions.apply``): only
calls that lower or keep risk apply. When the decider proposes only holds, or ``panel_on``
is ``acting`` and nothing would act, the panel stops after one request. If the challenger or
orchestrator fails, the decider's answer stands (still checked by code); if the decider fails,
nothing is applied and the rules run alone.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field

from . import rule_basis
from .ai_decisions import SYSTEM, AiAnswer, Ask, PanelSettings

# (system, payload, models, schema) -> (answer or None, model, requests made, why skipped)
RawAsk = Callable[[str, dict[str, Any], list[str], type[BaseModel]], tuple[Any, str, int, str]]
# () -> raw news facts (headlines, fear & greed); may raise
NewsFetch = Callable[[], dict[str, Any]]
# (now) -> advisory market intel (ADR-073) or None
IntelRead = Callable[[datetime], dict[str, Any] | None]


class Objection(BaseModel):
    """The challenger's case against one proposed call."""

    market: str
    objection: str = Field(max_length=500)
    strength: int = Field(ge=0, le=3, description="0 none, 1 weak, 2 real, 3 decisive")


class Challenge(BaseModel):
    """Every objection of one challenge."""

    objections: list[Objection] = Field(default_factory=list, max_length=20)


class MacroView(BaseModel):
    """The macro analyst's view (cached)."""

    regime: Literal["risk_on", "neutral", "risk_off"]
    confidence: float = Field(ge=0, le=1)
    key_events: list[str] = Field(default_factory=list, max_length=6)
    coin_notes: dict[str, str] = Field(default_factory=dict)
    summary: str = Field(max_length=800)


CHALLENGER = (
    """You are the CHALLENGER on a paper crypto trading panel (no real money). Another
model proposed the calls in `proposal`. For every call that is not `hold`, make the strongest
honest case AGAINST it from the facts (trend, R, distance to the next take-profit, recent
bars, volatility): what does it give up, what is it reacting to that may be noise? A skip of
an entry that argues with the trend rule's direction (longer trend, 200-bar average, macro
regime) gives up a trade the rule takes on purpose: rate that objection 3. `now_utc` is the
current time: a skip for an event before it is a skip for nothing, rate that 3 too. Rate each
objection 0 (none) to 3 (decisive). Do not invent facts; if a call is sound, say so with 0.

"""
    + rule_basis.PROMPT
)

MACRO = """You are the MACRO ANALYST on a paper crypto trading panel (no real money). From the
headlines and the Crypto Fear & Greed index given, judge the political, regulatory, monetary
and fundamental backdrop for crypto over the next few days: risk_on, neutral or risk_off, how
confident you are, the few events that matter most, and short notes per coin if any headline
is coin-specific. Headlines can be stale, duplicated or wrong: weigh them, do not repeat them.
When given, `coins` holds per-coin market numbers (24h volume vs its 7-day average, funding,
open interest change, order-book depth within 2%, crowding) and `claude_analyst` a senior
analyst's recent report (regime, bounce risk, event calendar, per-coin bias). Use them; say
"unknown" rather than guess where a figure is missing. `now_utc` is the current time: a scheduled
event before it has already happened, so do not call it upcoming."""

ORCHESTRATOR = (
    """You are the ORCHESTRATOR of a paper crypto trading panel (no real money) and
give the FINAL calls. You have the decider's `proposal`, the challenger's `objections`, and the
`macro` view. Keep a proposed call when its reasoning survives the objections and fits the
macro backdrop; change it (usually to hold) when a real objection (2-3) stands. Macro
risk_off argues for banking profit on longs; risk_on the same for shorts. Neither the macro
regime nor the longer trend is a reason to skip an entry: the trend rule owns the direction
(ADR-082), so turn such a skip into hold. `intel`, when present, is advisory market context
(volume, funding, open interest, depth, regime, bounce risk, upcoming events): it may support
banking profit, tightening a stop or skipping an entry for its location, an imminent event
or thin liquidity, never a bigger position or a looser stop. The same rules bind you as the
decider:

"""
    + SYSTEM
)


def _stamp(now: datetime) -> str:
    """The time a model is told, e.g. ``2026-12-30T20:06Z``."""
    return f"{now.astimezone(UTC):%Y-%m-%dT%H:%MZ}"


def macro_view(
    path: Path,
    raw: RawAsk,
    cfg: PanelSettings,
    news: NewsFetch,
    now: datetime,
) -> tuple[dict[str, Any] | None, int]:
    """
    The cached macro view, refreshed when older than ``macro_every_hours``.

    Args:
        path (Path): Cache file shared by every account.
        raw (RawAsk): Model client.
        cfg (PanelSettings): Panel settings.
        news (NewsFetch): News source.
        now (datetime): Current time (UTC).

    Returns:
        tuple: The view (with ``as_of_utc``) or None when there is none, and requests made.
    """
    cached: dict[str, Any] | None = None
    if path.exists():
        try:
            cached = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            cached = None
    if cached is not None:
        age = now - datetime.fromisoformat(str(cached.get("as_of_utc")))
        if age < timedelta(hours=cfg.macro_every_hours):
            return cached, 0
    if not cfg.macro_models:
        return cached, 0
    try:
        facts = news()
    except Exception:  # noqa: BLE001 - no news means the panel goes on without a fresh view
        return cached, 0
    facts = {**facts, "now_utc": _stamp(now)}
    answer, model, n, _ = raw(MACRO, facts, cfg.macro_models, MacroView)
    if answer is None:
        return cached, n
    view = {**answer.model_dump(), "as_of_utc": now.astimezone(UTC).isoformat(), "model": model}
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(view, sort_keys=True), encoding="utf-8")
    tmp.replace(path)
    return view, n


def make_ask(
    raw: RawAsk,
    decider_models: list[str],
    cfg: PanelSettings,
    macro_path: Path,
    news: NewsFetch,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    intel: IntelRead | None = None,
) -> Ask:
    """
    The AI step's ``ask``: the decider alone, or the four-model panel when enabled.

    Args:
        raw (RawAsk): Model client.
        decider_models (list[str]): The decider's models (``ai_trade_decisions.models``).
        cfg (PanelSettings): Panel settings.
        macro_path (Path): Shared macro cache file.
        news (NewsFetch): News source for the macro analyst.
        clock (Callable[[], datetime]): Wall clock (tests).
        intel (IntelRead | None): Advisory market intel for every model (ADR-073).

    Returns:
        Ask: ``(system, payload) -> (answer, model, requests, why skipped)``.
    """

    def ask(system: str, payload: dict[str, Any]) -> tuple[AiAnswer | None, str, int, str]:
        calls = 0
        macro: dict[str, Any] | None = None
        now = clock()
        if cfg.enabled:
            macro, calls = macro_view(macro_path, raw, cfg, news, now)
        # Reason: without the time, a model dates a calendar event from an hour-old report and
        # waits for one that is already out (ADR-110).
        body = {**payload, "now_utc": _stamp(now)}
        if macro:
            body = {**body, "macro": macro}
        context = None
        if intel is not None:
            try:
                context = intel(now)
            except Exception:  # noqa: BLE001 - intel is optional context, never a blocker
                context = None
        if context:
            body = {**body, "intel": context}
        first, model, n, why = raw(system, body, decider_models, AiAnswer)
        calls += n
        if first is None or not cfg.enabled:
            return first, model, calls, why
        acting = [c for c in first.calls if c.action != "hold"]
        if not acting and cfg.panel_on == "acting":
            return first, f"{model} (all hold, no panel)", calls, ""
        proposal = [c.model_dump(mode="json") for c in first.calls]
        challenge, ch_model, n, _ = raw(
            CHALLENGER, {**body, "proposal": proposal}, cfg.challenger_models, Challenge
        )
        calls += n
        objections = [] if challenge is None else challenge.model_dump()["objections"]
        final, or_model, n, why = raw(
            ORCHESTRATOR,
            {**body, "proposal": proposal, "objections": objections},
            cfg.orchestrator_models,
            AiAnswer,
        )
        calls += n
        if final is None:
            # Reason: the decider's calls still pass every code check; only the review is lost.
            return first, f"{model} (orchestrator failed: {why[:120]})", calls, ""
        who = f"panel: decider {model}, challenger {ch_model if challenge else 'failed'}, "
        return final, f"{who}orchestrator {or_model}", calls, ""

    return ask
