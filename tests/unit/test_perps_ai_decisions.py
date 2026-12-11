"""AI step in the paper perps cycle (ADR-059): only risk-lowering calls apply; failures fall
back to the rules. Values are TEST FIXTURES with no market meaning."""

from __future__ import annotations

import dataclasses
from datetime import timedelta
from decimal import Decimal as D
from pathlib import Path
from typing import Any

from tests.perps_support import T0, fixture_params
from tests.unit.test_perps_session import DOWN, Feed, _session
from trader.perps import ai_decisions as ai
from trader.perps.account_state import dump_account, load_account
from trader.perps.math import PerpSide
from trader.perps.session import describe
from trader.perps.simulator import PaperPerpsAccount

M = {"SOL": D(100), "ETH": D(2000)}
LADDER = {
    "stop_loss_pct_of_collateral": "30",
    "take_profit_1_r": "2",
    "take_profit_1_close_pct": "25",
    "take_profit_2_r": "4",
    "take_profit_2_close_pct": "25",
    "take_profit_3_r": "6",
}
CFG = ai.AiTradeDecisions(models=["m"], daily_call_budget={"main": 3}, ask_from_r=D(1))


def _acct() -> PaperPerpsAccount:
    a = PaperPerpsAccount.start(fixture_params(**LADDER), T0)
    assert a.open("SOL", PerpSide.LONG, M, T0).approved
    return a


def _up(a: PaperPerpsAccount, r: str) -> dict[str, D]:
    """Marks with SOL ``r`` R above its entry."""
    p = a.positions["SOL"]
    assert p.initial_stop is not None
    return {**M, "SOL": p.entry_price + D(r) * (p.entry_price - p.initial_stop)}


def _answer(*calls: dict[str, Any]) -> ai.AiAnswer:
    return ai.AiAnswer.model_validate({"calls": list(calls)})


def _q(a: PaperPerpsAccount, fills: dict[str, D]) -> list[ai.Question]:
    return ai.questions(a, {"SOL": PerpSide.LONG, "ETH": None}, fills, D(1), T0)


def test_nothing_is_asked_until_a_position_is_in_profit_or_an_entry_is_due() -> None:
    a = _acct()
    assert _q(a, _up(a, "0.5")) == []
    qs = _q(a, _up(a, "1.2"))
    assert [(q.market, q.kind) for q in qs] == [("SOL", "position")]
    entry = ai.questions(a, {"SOL": PerpSide.LONG, "ETH": PerpSide.SHORT}, M, D(1), T0)
    assert [(q.market, q.kind) for q in entry] == [("SOL", "position"), ("ETH", "entry")]


def test_take_profit_closes_part_of_a_winner_and_is_journaled() -> None:
    a = _acct()
    fills = _up(a, "1.5")
    size = a.positions["SOL"].size_usd
    call = {"market": "SOL", "action": "take_profit", "close_pct": 40, "reason": "fading"}
    assert ai.apply(a, _answer(call), _q(a, fills), fills, T0, T0, "act", "m") == set()
    assert a.positions["SOL"].size_usd == size - (size * D("0.4")).quantize(D("0.01"))
    tp = [e for e in a.events if e["event"] == "TAKE_PROFIT"][-1]
    assert tp["step"] == "AI" and D(tp["pnl_usd"]) > 0
    dec = a.events[-1]
    assert dec["event"] == "AI_DECISION" and dec["applied"] and dec["refused"] is None
    assert describe(dec).startswith("AI on SOL: take 40% profit")


def test_full_take_profit_closes_and_a_reentry_needs_the_model_to_say_enter() -> None:
    a = _acct()
    fills = _up(a, "2.5")
    call = {"market": "SOL", "action": "take_profit", "close_pct": 100}
    ai.apply(a, _answer(call), _q(a, fills), fills, T0, T0, "act", "m")
    assert "SOL" not in a.positions and {"SOL"} <= a.stopped_today & a.won_today
    qs = _q(a, fills)
    assert [(q.market, q.kind) for q in qs] == [("SOL", "reentry")]
    ai.apply(a, _answer({"market": "SOL", "action": "enter"}), qs, fills, T0, T0, "act", "m")
    assert "SOL" not in a.stopped_today
    a.apply_signal("SOL", PerpSide.LONG, fills, T0)
    assert "SOL" in a.positions


def test_calls_that_would_add_risk_are_refused() -> None:
    a = _acct()
    fills = _up(a, "1.5")
    p = a.positions["SOL"]
    stop = a.stop_price(p)
    assert stop is not None
    qs = _q(a, fills)
    bad = [
        {"market": "SOL", "action": "tighten_stop", "stop_price": str(stop - 1)},  # looser
        {"market": "ETH", "action": "enter"},  # not asked
        {"market": "SOL", "action": "skip"},  # not a position action
    ]
    for c in bad:
        ai.apply(a, _answer(c), qs, fills, T0, T0, "act", "m")
        assert a.events[-1]["refused"] and not a.events[-1]["applied"]
    past = {"market": "SOL", "action": "tighten_stop", "stop_price": str(fills["SOL"])}
    ai.apply(a, _answer(past), qs, fills, T0, T0, "act", "m")
    assert a.events[-1]["refused"] == "new stop is at or past the price"
    assert a.stop_price(p) == stop
    loser = {**M, "SOL": p.entry_price * D("0.99")}
    tp = {"market": "SOL", "action": "take_profit", "close_pct": 50}
    ai.apply(a, _answer(tp), qs, loser, T0, T0, "act", "m")
    assert a.events[-1]["refused"] == "take_profit only on a winning position"


def test_tighter_stop_applies_and_the_ladder_never_loosens_it() -> None:
    a = _acct()
    fills = _up(a, "1.5")
    p = a.positions["SOL"]
    new = p.entry_price * D("1.01")
    call = {"market": "SOL", "action": "tighten_stop", "stop_price": str(new)}
    ai.apply(a, _answer(call), _q(a, fills), fills, T0, T0, "act", "m")
    assert a.stop_price(p) == new
    tp1 = a.tp_price(p, 0)
    assert tp1 is not None
    a.mark({**M, "SOL": tp1}, T0 + timedelta(hours=1), favorable={"SOL": tp1})
    assert p.tps_hit == 1 and a.stop_price(p) == new  # breakeven is below the AI's stop


def test_shadow_mode_journals_without_changing_anything() -> None:
    a = _acct()
    fills = _up(a, "1.5")
    before = dump_account(a)
    out = ai.apply(
        a, _answer({"market": "SOL", "action": "close"}), _q(a, fills), fills, T0, T0, "shadow", "m"
    )
    assert out == set() and a.events[-1]["mode"] == "shadow" and not a.events[-1]["applied"]
    assert dump_account(a) == before


def test_failures_and_the_budget_leave_the_rules_alone() -> None:
    a = _acct()
    fills = _up(a, "1.5")
    meta: dict[str, Any] = {}

    def boom(system: str, payload: dict[str, Any]) -> Any:
        raise RuntimeError("HTTP 401: key not valid")

    targets = {"SOL": PerpSide.LONG, "ETH": None}
    args = (targets, fills, {"SOL": [], "ETH": []}, {}, "4h", T0, T0, meta)
    assert ai.step(a, boom, CFG, "act", "main", *args) == set()
    assert a.events[-1]["event"] == "AI_DECISION_SKIPPED" and "401" in a.events[-1]["reason"]
    assert "SOL" in a.positions and meta["ai_calls"]["calls"] == 1
    meta["ai_calls"]["calls"] = 3
    seen: list[dict[str, Any]] = []
    ai.step(a, lambda s, p: (seen.append(p), (None, "m", 1, ""))[1], CFG, "act", "main", *args)
    assert seen == [] and "budget" in a.events[-1]["reason"]


def test_won_today_survives_a_restart_and_clears_at_the_day_roll() -> None:
    a = _acct()
    a.won_today.add("ETH")
    b = load_account(a.params, dump_account(a))
    assert b.won_today == {"ETH"}
    b.mark(M, T0 + timedelta(days=1))
    assert b.won_today == set()


def test_session_skips_an_entry_the_model_skips_and_keeps_rules_when_off(tmp_path: Path) -> None:
    asked: list[dict[str, Any]] = []

    def ask(system: str, payload: dict[str, Any]) -> tuple[ai.AiAnswer, str, int, str]:
        asked.append(payload)
        calls = [{"market": q["market"], "action": "skip"} for q in payload["questions"]]
        return _answer(*calls), "m", 1, ""

    on = dataclasses.replace(fixture_params(**LADDER), ai_decisions="act")
    feed = Feed(DOWN)
    s, _ = _session(tmp_path / "on", feed, params=on, ai_ask=ask, ai_cfg=CFG)
    events = s.cycle(feed.now())
    assert [e["event"] for e in events].count("OPENED") == 0 and len(asked) == 1
    assert {q["kind"] for q in asked[0]["questions"]} == {"entry"}
    assert s.meta["ai_calls"]["calls"] == 1
    off, _ = _session(tmp_path / "off", feed, params=fixture_params(**LADDER), ai_ask=ask)
    assert [e["event"] for e in off.cycle(feed.now())].count("OPENED") == 2
    assert len(asked) == 1
