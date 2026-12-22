"""ADR-090: the AI's answers on a flip bar reach the right question, and a re-entry follows a
win. Values are TEST FIXTURES with no market meaning."""

from __future__ import annotations

import dataclasses
from datetime import timedelta
from decimal import Decimal as D
from pathlib import Path
from typing import Any

import pytest

from tests.perps_support import T0, fixture_params, no_stop_params
from tests.unit.test_perps_ai_decisions import CFG, LADDER, M, _acct, _answer
from tests.unit.test_perps_session import DOWN, Feed, _session
from trader.perps import ai_decisions as ai
from trader.perps.ai_pairing import CLOSING, REPEATED
from trader.perps.backtest import Bar
from trader.perps.math import PerpSide
from trader.perps.simulator import PaperPerpsAccount

HOLD = {"market": "SOL", "action": "hold"}
SKIP = {"market": "SOL", "action": "skip", "skip_basis": "entry_location"}


def _flip() -> tuple[Any, list[ai.Question]]:
    """A long SOL position on the bar the rule turns short."""
    a = _acct()
    qs = ai.questions(a, {"SOL": PerpSide.SHORT, "ETH": None}, M, D(1), T0)
    assert [(q.kind, q.side.value) for q in qs] == [("position", "long"), ("entry", "short")]
    return a, qs


def _apply(a: Any, qs: list[ai.Question], *calls: dict[str, Any]) -> tuple[set[str], list[Any]]:
    n = len(a.events)
    skipped = ai.apply(a, _answer(*calls), qs, M, T0, T0, "act", "m")
    return skipped, [(e["side"], e["applied"], e["refused"]) for e in a.events[n:]]


@pytest.mark.parametrize("order", [(HOLD, SKIP), (SKIP, HOLD)])
def test_a_skip_of_a_flip_entry_counts_in_either_order(order: tuple[dict[str, Any], ...]) -> None:
    skipped, log = _apply(*_flip(), *order)
    assert skipped == {"SOL"}
    assert sorted(log) == [("long", False, CLOSING), ("short", True, None)]


def test_two_holds_let_the_flip_entry_open_with_its_own_confidence() -> None:
    a, qs = _flip()
    skipped, log = _apply(a, qs, {**HOLD, "confidence": 20}, {**HOLD, "confidence": 60})
    assert skipped == set() and log == [("long", False, CLOSING), ("short", False, None)]
    assert a.events[-1]["confidence"] == 60


def test_a_lone_hold_is_about_the_entry_and_a_third_call_is_repeated() -> None:
    assert _apply(*_flip(), HOLD) == (set(), [("short", False, None)])
    skipped, log = _apply(*_flip(), HOLD, HOLD, SKIP)
    assert skipped == set() and log[-1] == ("short", False, REPEATED)


def test_acting_on_the_closing_position_is_refused_and_a_direction_skip_still_is() -> None:
    a, qs = _flip()
    trend = {**SKIP, "skip_basis": "trend"}
    skipped, log = _apply(a, qs, {"market": "SOL", "action": "close"}, trend)
    assert skipped == set() and "SOL" in a.positions and "SOL" not in a.stopped_today
    assert log[0] == ("long", False, CLOSING) and "ADR-082" in str(log[1][2])


def test_session_closes_the_position_but_skips_the_flip_entry(tmp_path: Path) -> None:
    def ask(system: str, body: dict[str, Any]) -> tuple[ai.AiAnswer, str, int, str]:
        flip = [q["market"] for q in body["questions"] if q["kind"] == "position"]
        calls = [
            {"market": q["market"], "action": "hold" if q["kind"] == "position" else "skip"}
            for q in body["questions"]
            if q["market"] in flip
        ]
        return _answer(*calls), "m", 1, ""

    on = dataclasses.replace(fixture_params(**LADDER), ai_decisions="act")
    feed = Feed(DOWN)
    cfg = CFG.model_copy(update={"daily_call_budget": {"main": 100}})
    s, _ = _session(tmp_path, feed, params=on, ai_ask=ask, ai_cfg=cfg)
    s.cycle(feed.now())
    assert s.acct is not None
    s.acct.positions["SOL"].side = PerpSide.LONG  # now against the rule: the next bar flips it
    s.acct.positions["SOL"].initial_stop = None
    s.acct.positions["SOL"].stop_price = None
    s._save()
    feed.closes.append(feed.closes[-1] * 0.999)
    events = s.cycle(feed.now())
    assert "SOL" not in s.acct.positions
    sol = [e["event"] for e in events if e.get("market") == "SOL"]
    assert "CLOSED" in sol and "OPENED" not in sol


def test_an_open_that_keeps_the_old_side_counts_only_on_a_confirmed_setup() -> None:
    # ADR-087: on an `entry` coin the AI may open the other side; on a flip that is the side
    # already held, so the position stays.
    keep = {"market": "SOL", "action": "open", "side": "long"}
    for setup, want in (("ok", {"SOL": PerpSide.LONG}), ("volume below", {})):
        a, qs = _flip()
        a.params = dataclasses.replace(a.params, ai_authority="full")
        steer: dict[str, PerpSide] = {}
        setups = {"SOL": {"long": setup, "short": "ok"}}
        ai.apply(a, _answer(HOLD, keep), qs, M, T0, T0, "act", "m", steer, setups)
        assert steer == want and "SOL" in a.positions


def test_a_position_the_ai_steered_is_not_a_flip_and_may_be_closed() -> None:
    a = _acct()
    a.params = dataclasses.replace(a.params, ai_decisions="act", ai_authority="full")
    meta: dict[str, Any] = {"ai_steer": {"SOL": {"side": "long", "opened": True}}}
    seen: list[str] = []

    def ask(system: str, body: dict[str, Any]) -> tuple[ai.AiAnswer, str, int, str]:
        seen.extend(q["kind"] for q in body["questions"] if q["market"] == "SOL")
        return _answer({"market": "SOL", "action": "close"}), "m", 1, ""

    targets = {"SOL": PerpSide.SHORT, "ETH": None}
    bars: dict[str, Any] = {"SOL": [], "ETH": []}
    ai.step(a, ask, CFG, "act", "main", targets, M, bars, {}, "4h", T0, T0, meta)
    assert seen == ["position"] and "SOL" not in a.positions


def test_an_answer_about_the_closing_position_is_never_graded() -> None:
    a = _acct()
    meta: dict[str, Any] = {}
    targets = {"SOL": PerpSide.SHORT, "ETH": None}
    bars: dict[str, Any] = {"SOL": [Bar(T0, D(100), D(100), D(100), D(100))], "ETH": []}

    def ask(system: str, body: dict[str, Any]) -> tuple[ai.AiAnswer, str, int, str]:
        return _answer(HOLD, SKIP), "m", 1, ""

    assert ai.step(a, ask, CFG, "act", "main", targets, M, bars, {}, "4h", T0, T0, meta) == {"SOL"}
    assert [(p["action"], p["side"]) for p in meta["ai_pending"]] == [("skip", "short")]


def test_a_liquidation_ends_the_right_to_reenter() -> None:
    a = PaperPerpsAccount.start(no_stop_params(), T0)
    assert a.open("SOL", PerpSide.LONG, M, T0).approved
    a.won_today.add("SOL")
    a.mark({**M, "SOL": D(1)}, T0 + timedelta(hours=1))
    assert "LIQUIDATED" in [e["event"] for e in a.events] and a.won_today == set()


def test_a_reentry_needs_the_last_trade_to_have_won() -> None:
    # Degen, 2026-12-20: ETH short won at 13:03, the long after it was stopped at 15:00, and
    # the 13:03 win still allowed a "re-entry" at 20:02, which was stopped too.
    a = _acct()
    up, down = {**M, "SOL": D(110)}, {**M, "SOL": D(90)}
    assert a.close("SOL", up, T0, reason="SIGNAL_CHANGED") and a.won_today == {"SOL"}
    assert a.open("SOL", PerpSide.LONG, M, T0).approved
    later = T0 + timedelta(hours=1)
    a.mark(down, later)
    assert "SOL" not in a.positions and "SOL" in a.stopped_today and a.won_today == set()
    assert ai.questions(a, {"SOL": PerpSide.LONG, "ETH": None}, down, D(1), later) == []


def test_a_win_after_a_loss_allows_the_reentry_again() -> None:
    a = _acct()
    a.close("SOL", {**M, "SOL": D(99)}, T0, reason="SIGNAL_CHANGED")
    assert a.won_today == set()
    assert a.open("SOL", PerpSide.LONG, M, T0).approved
    a.close("SOL", {**M, "SOL": D(110)}, T0, reason="AI_TAKE_PROFIT")
    a.stopped_today.add("SOL")
    qs = ai.questions(a, {"SOL": PerpSide.LONG, "ETH": None}, M, D(1), T0)
    assert [q.kind for q in qs] == ["reentry"]
