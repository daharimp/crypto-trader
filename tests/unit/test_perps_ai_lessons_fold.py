"""ADR-070: hourly calls graded over 24 hours, same-bar calls folded, banks counted."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest
from pydantic import ValidationError

from tests.perps_support import T0
from tests.unit.test_perps_ai_decisions import (
    CFG,
    _acct,
    _answer,
    _bars,
    _pending,
    _q,
    _up,
)
from trader.perps import ai_decisions as ai
from trader.perps import ai_lessons
from trader.perps.account_state import dump_account, load_account
from trader.perps.math import PerpSide


def test_follow_hours_turns_into_bars_per_timeframe() -> None:
    cfg = CFG.model_copy(update={"follow_hours": 24})
    assert cfg.bars_to_follow("1h") == 24
    assert cfg.bars_to_follow("4h") == 6
    # Without follow_hours (or on an unknown timeframe) the old bar count stands.
    assert CFG.bars_to_follow("1h") == CFG.follow_bars
    assert cfg.bars_to_follow("15m") == CFG.follow_bars
    with pytest.raises(ValidationError):
        ai.AiTradeDecisions(models=["m"], daily_call_budget={"main": 1}, follow_hours=0)


def test_calls_of_one_bar_decided_by_one_move_count_once() -> None:
    a = _acct()
    holds = [_pending("hold", market=m) for m in ("SOL", "ETH", "BTC")]
    meta: dict[str, Any] = {"ai_pending": [*holds, _pending("take_profit")]}
    falling = _bars(T0, ["99", "96", "94"])
    bars = {m: falling for m in ("SOL", "ETH", "BTC")}
    assert ai_lessons.grade_due(a, meta, bars, 3, T0) == 4
    # Every call is still journaled for the daily review.
    graded = [e for e in a.events if e["event"] == "AI_DECISION_GRADED"]
    assert len(graded) == 4
    rec = ai_lessons.track_record(meta, 24, "1h")
    assert rec is not None
    assert rec["tally_by_action"]["hold"] == {"right": 0, "wrong": 1, "neutral": 0}
    (fold,) = [r for r in rec["latest"] if r["action"] == "hold"]
    assert fold["market"] == "SOL, ETH, BTC" and fold["calls"] == 3
    assert "24 1h bars later" in rec["how_graded"]


def test_calls_of_different_bars_or_verdicts_are_not_folded() -> None:
    a = _acct()
    later = (T0 + timedelta(hours=4)).isoformat()
    meta: dict[str, Any] = {
        "ai_pending": [_pending("hold"), _pending("hold", bar=later, market="ETH")]
    }
    bars = {"SOL": _bars(T0, ["90", "90"]), "ETH": _bars(T0, ["90", "90", "90"])}
    assert ai_lessons.grade_due(a, meta, bars, 1, T0) == 2
    assert meta["ai_memory"]["tally"]["hold"]["wrong"] == 2


def test_the_model_is_told_how_often_it_already_banked_and_it_survives_a_restart() -> None:
    a = _acct()
    fills = _up(a, "1.5")
    call = {"market": "SOL", "action": "take_profit", "close_pct": 25}
    ai.apply(a, _answer(call), _q(a, fills), fills, T0, T0, "act", "m")
    assert a.positions["SOL"].ai_banks == 1
    again = load_account(a.params, dump_account(a))
    assert again.positions["SOL"].ai_banks == 1
    seen: list[dict[str, Any]] = []

    def ask(system: str, payload: dict[str, Any]) -> tuple[ai.AiAnswer, str, int, str]:
        seen.append(payload)
        return _answer({"market": "SOL", "action": "hold"}), "m", 1, ""

    sol = _bars(T0, ["100"] * 3)
    targets = {"SOL": PerpSide.LONG, "ETH": None}
    bars = {"SOL": sol, "ETH": []}
    ai.step(again, ask, CFG, "act", "main", targets, fills, bars, {}, "4h", T0, T0, {})
    (pos,) = [q for q in seen[0]["questions"] if q.get("market") == "SOL"]
    assert pos["times_you_banked"] == 1 and pos["realized_so_far_usd"] > 0


def test_old_state_without_a_bank_count_loads_as_zero() -> None:
    a = _acct()
    state = dump_account(a)
    for p in state["positions"].values():
        p.pop("ai_banks", None)
    assert load_account(a.params, state).positions["SOL"].ai_banks == 0
