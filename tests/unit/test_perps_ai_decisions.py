"""AI step in the paper perps cycle (ADR-059): only risk-lowering calls apply; failures fall
back to the rules. Values are TEST FIXTURES with no market meaning."""

from __future__ import annotations

import dataclasses
from datetime import timedelta
from decimal import Decimal as D
from pathlib import Path
from typing import Any

import pytest

from tests.perps_support import T0, fixture_params, no_stop_params
from tests.unit.test_perps_session import DOWN, Feed, _session
from trader.perps import ai_decisions as ai
from trader.perps import ai_panel
from trader.perps.account_state import dump_account, load_account
from trader.perps.math import PerpSide
from trader.perps.params import load_perps_params
from trader.perps.review_agents import load_assistant_settings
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


def _bank(stop: D | None, close_pct: int = 50) -> dict[str, Any]:
    call = {"market": "SOL", "action": "take_profit", "close_pct": close_pct, "reason": "bank"}
    return call if stop is None else {**call, "stop_price": str(stop)}


@pytest.mark.parametrize("side", [PerpSide.LONG, PerpSide.SHORT])
def test_a_bank_that_names_a_tighter_stop_also_moves_it(side: PerpSide) -> None:
    """ADR-108: the main bot's SOL short said "bank half, stop to breakeven"; only half happened."""
    a = PaperPerpsAccount.start(fixture_params(**LADDER), T0)
    assert a.open("SOL", side, M, T0).approved
    fills, p = _up(a, "1.5"), a.positions["SOL"]
    qs = ai.questions(a, {"SOL": side, "ETH": None}, fills, D(1), T0)
    ai.apply(a, _answer(_bank(p.entry_price)), qs, fills, T0, T0, "act", "m")
    assert a.stop_price(a.positions["SOL"]) == p.entry_price and p.ai_banks == 1
    dec, tp = a.events[-1], [e for e in a.events if e["event"] == "TAKE_PROFIT"][-1]
    assert dec["stop_moved"] is True and dec["stop_refused"] is None
    assert f"take 50% profit and move the stop to {p.entry_price}" in describe(dec)
    assert "stop moved" not in describe(tp)


def test_a_bank_stands_when_its_stop_may_not_move() -> None:
    a = _acct()
    fills, p = _up(a, "1.5"), a.positions["SOL"]
    old, size = a.stop_price(p), p.size_usd
    assert old is not None
    for bad, why in ((old - 1, "not tighter"), (fills["SOL"], "past the price")):
        ai.apply(a, _answer(_bank(bad)), _q(a, fills), fills, T0, T0, "act", "m")
        dec = a.events[-1]
        assert dec["applied"] and dec["stop_moved"] is False and why in dec["stop_refused"]
        assert a.stop_price(p) == old and "stop not moved to" in describe(dec)
    assert p.size_usd < size


def test_the_journal_matches_the_stop_when_the_bank_shifts_it_by_a_cent() -> None:
    """The stop is judged once, after the bank, so journal and account cannot disagree."""
    for i in range(200):
        a = PaperPerpsAccount.start(fixture_params(**LADDER), T0)
        assert a.open("SOL", PerpSide.SHORT, M, T0).approved
        fills, p = _up(a, "1.5"), a.positions["SOL"]
        old = a.stop_price(p)
        assert old is not None
        asked = (old - D(i - 100) / 100_000).quantize(D("0.00001"))
        qs = ai.questions(a, {"SOL": PerpSide.SHORT, "ETH": None}, fills, D(1), T0)
        ai.apply(a, _answer(_bank(asked, 33)), qs, fills, T0, T0, "act", "m")
        assert a.events[-1]["stop_moved"] is (p.moved_stop == asked)


def test_a_bank_for_a_held_coin_that_was_not_asked_about_is_refused() -> None:
    a = _acct()
    p = a.positions["SOL"]
    ai.apply(a, _answer(_bank(p.entry_price)), [], {}, T0, T0, "act", "m")
    assert a.events[-1]["refused"] == "coin was not asked about" and p.ai_banks == 0


def test_a_bank_without_a_stop_a_full_close_and_shadow_leave_no_stop_claim() -> None:
    a = _acct()
    fills, p = _up(a, "1.5"), a.positions["SOL"]
    old = a.stop_price(p)
    ai.apply(a, _answer(_bank(p.entry_price)), _q(a, fills), fills, T0, T0, "shadow", "m")
    assert a.stop_price(p) == old and "stop_moved" not in a.events[-1]
    assert "stop to" not in describe(a.events[-1])
    ai.apply(a, _answer(_bank(None)), _q(a, fills), fills, T0, T0, "act", "m")
    assert a.stop_price(p) == old and "stop_moved" not in a.events[-1]
    ai.apply(a, _answer(_bank(p.entry_price, 100)), _q(a, fills), fills, T0, T0, "act", "m")
    assert "SOL" not in a.positions and "stop_moved" not in a.events[-1]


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


# --- ADR-060: the AI learns from its graded calls ------------------------------------------
def _bars(start: Any, closes: list[str], low: str | None = None) -> list[Any]:
    from trader.perps.backtest import Bar

    out = []
    for i, c in enumerate(closes):
        lo = D(low) if low is not None and i == 0 else D(c)
        out.append(Bar(start + timedelta(hours=4 * (i + 1)), D(c), max(D(c), lo), lo, D(c)))
    return out


def _pending(action: str, side: str = "long", **kw: Any) -> dict[str, Any]:
    return {
        "bar": T0.isoformat(),
        "at_utc": T0.isoformat(),
        "market": "SOL",
        "action": action,
        "side": side,
        "price": "100",
        "r_unit": "2",
        "stop_price": None,
        "reason": "x",
        "applied": True,
        **kw,
    }


def test_calls_are_graded_by_what_the_price_did_next() -> None:
    from trader.perps import ai_lessons

    a = _acct()
    meta: dict[str, Any] = {
        "ai_pending": [
            _pending("take_profit"),  # price then falls 3R: banking was right
            _pending("hold"),  # same fall: holding was wrong
            _pending("skip", side="short"),  # a short entry would have won: skip was wrong
            _pending("tighten_stop", stop_price="99"),  # hit at 98, ends below: right
            _pending("enter", market="ETH"),  # ETH has too few bars yet: stays pending
        ]
    }
    bars = {"SOL": _bars(T0, ["99", "96", "94"], low="98"), "ETH": _bars(T0, ["2000"])}
    assert ai_lessons.grade_due(a, meta, bars, 3, T0) == 4
    verdicts = [(e["action"], e["verdict"]) for e in a.events if e["event"] == "AI_DECISION_GRADED"]
    assert verdicts == [
        ("take_profit", "right"),
        ("hold", "wrong"),
        ("skip", "wrong"),
        ("tighten_stop", "right"),
    ]
    assert [p["market"] for p in meta["ai_pending"]] == ["ETH"]
    rec = ai_lessons.track_record(meta, 3)
    assert rec is not None and rec["tally_by_action"]["hold"] == {
        "right": 0,
        "wrong": 1,
        "neutral": 0,
    }
    assert len(rec["latest"]) == 4 and rec["latest"][0]["move_after"] == "-3.00R"


def test_small_moves_are_neutral_and_refused_calls_are_never_kept() -> None:
    from trader.perps import ai_lessons

    a = _acct()
    meta: dict[str, Any] = {"ai_pending": [_pending("close")]}
    assert ai_lessons.grade_due(a, meta, {"SOL": _bars(T0, ["100.2"])}, 1, T0) == 1
    assert a.events[-1]["verdict"] == "neutral"
    ai_lessons.remember(meta, {"refused": "no", "price": "1", "side": "long", "at_utc": "x"}, T0)
    assert meta["ai_pending"] == [] and ai_lessons.track_record({}, 6) is None


def test_the_next_request_carries_the_track_record_and_new_calls_wait_for_grading() -> None:
    a = _acct()
    fills = _up(a, "1.5")
    meta: dict[str, Any] = {
        "ai_memory": {"recent": [], "tally": {"close": {"right": 2, "wrong": 0, "neutral": 0}}}
    }
    seen: list[dict[str, Any]] = []

    def ask(system: str, payload: dict[str, Any]) -> tuple[ai.AiAnswer, str, int, str]:
        seen.append(payload)
        return _answer({"market": "SOL", "action": "hold", "reason": "trend intact"}), "m", 1, ""

    sol = _bars(T0 - timedelta(days=2), ["100"] * 3)
    targets = {"SOL": PerpSide.LONG, "ETH": None}
    ai.step(
        a, ask, CFG, "act", "main", targets, fills, {"SOL": sol, "ETH": []}, {}, "4h", T0, T0, meta
    )
    assert seen[0]["your_track_record"]["tally_by_action"]["close"]["right"] == 2
    (p,) = meta["ai_pending"]
    assert p["action"] == "hold" and p["side"] == "long" and D(p["r_unit"]) > 0
    assert p["bar"] == sol[-1].open_time_utc.isoformat()


def test_an_account_without_a_ladder_is_still_asked_about_its_winners() -> None:
    a = PaperPerpsAccount.start(fixture_params(stop_loss_pct_of_collateral="30"), T0)
    assert a.open("SOL", PerpSide.LONG, M, T0).approved
    p = a.positions["SOL"]
    assert p.initial_stop is None
    stop = a.stop_price(p)
    assert stop is not None
    up = {**M, "SOL": p.entry_price + 2 * (p.entry_price - stop)}
    assert ai.r_now(a, "SOL", up["SOL"]) == 2
    assert [(q.market, q.kind) for q in _q(a, up)] == [("SOL", "position")]


def test_a_winner_without_a_ladder_is_still_asked_about_after_the_ai_tightens_its_stop() -> None:
    # ADR-096: the moved stop used to erase R, so the coin no longer triggered a question
    # and the AI could not bank profit on it.
    a = PaperPerpsAccount.start(fixture_params(stop_loss_pct_of_collateral="30"), T0)
    assert a.open("SOL", PerpSide.LONG, M, T0).approved
    p = a.positions["SOL"]
    first, unit = a.stop_price(p), ai.r_unit(a, "SOL")
    assert first is not None and unit is not None
    up = {**M, "SOL": p.entry_price + 2 * unit}
    tight = p.entry_price + unit
    call = {"market": "SOL", "action": "tighten_stop", "stop_price": str(tight)}
    ai.apply(a, _answer(call), _q(a, up), up, T0, T0, "act", "m")
    assert a.stop_price(p) == tight and p.initial_stop is None
    assert ai.r_unit(a, "SOL") == unit and ai.r_now(a, "SOL", up["SOL"]) == 2
    assert [(q.market, q.kind) for q in _q(a, up)] == [("SOL", "position")]
    below = {**M, "SOL": p.entry_price + unit / 2}
    assert _q(a, below) == []  # edge: under 1R nothing is asked, as before
    size = p.size_usd
    bank = {"market": "SOL", "action": "take_profit", "close_pct": 50}
    ai.apply(a, _answer(bank), _q(a, up), up, T0, T0, "act", "m")
    assert a.events[-1]["applied"] and p.size_usd < size
    assert a.stop_price(p) == tight  # the tightened stop itself never moves back


def test_a_tightened_position_below_1r_may_only_be_held_without_a_ladder() -> None:
    # ADR-096: with R unknown the AI could still act here, unlike on any other position.
    a = PaperPerpsAccount.start(fixture_params(stop_loss_pct_of_collateral="30"), T0)
    assert a.open("SOL", PerpSide.LONG, M, T0).approved
    p, unit = a.positions["SOL"], ai.r_unit(a, "SOL")
    assert unit is not None
    p.moved_stop = p.entry_price
    fills = {**M, "SOL": p.entry_price + unit / 5}
    qs = _q_act(a, fills)
    assert [(q.market, q.may_act) for q in qs] == [("SOL", False), ("ETH", True)]
    ai.apply(a, _answer({"market": "SOL", "action": "close"}), qs, fills, T0, T0, "act", "m")
    assert "SOL" in a.positions and "act_from_r" in a.events[-1]["refused"]


def test_r_is_unknown_when_the_account_has_no_stop() -> None:
    a = PaperPerpsAccount.start(no_stop_params(), T0)
    assert a.open("SOL", PerpSide.LONG, M, T0).approved
    a.positions["SOL"].moved_stop = D(101)
    assert ai.r_unit(a, "SOL") is None


def _q_act(a: PaperPerpsAccount, fills: dict[str, D]) -> list[ai.Question]:
    # An entry on ETH makes the model be asked; SOL comes along for context.
    targets = {"SOL": PerpSide.LONG, "ETH": PerpSide.SHORT}
    return ai.questions(a, targets, fills, D(1), T0, act_from_r=D(1))


def test_a_position_below_act_from_r_is_shown_but_may_only_be_held() -> None:
    # ADR-076: SOL at 0.2R is asked about only because ETH's entry triggered the request.
    a = _acct()
    fills = _up(a, "0.2")
    qs = _q_act(a, fills)
    assert [(q.market, q.kind, q.may_act) for q in qs] == [
        ("SOL", "position", False),
        ("ETH", "entry", True),
    ]
    p = a.positions["SOL"]
    stop, size = a.stop_price(p), p.size_usd
    assert stop is not None
    tighter = stop + (fills["SOL"] - stop) / 2
    for c in (
        {"market": "SOL", "action": "tighten_stop", "stop_price": str(tighter)},
        {"market": "SOL", "action": "take_profit", "close_pct": 50},
        {"market": "SOL", "action": "close"},
    ):
        ai.apply(a, _answer(c), qs, fills, T0, T0, "act", "m")
        assert not a.events[-1]["applied"]
        assert "act_from_r" in a.events[-1]["refused"]
    assert "SOL" in a.positions and a.stop_price(p) == stop and p.size_usd == size
    ai.apply(a, _answer({"market": "SOL", "action": "hold"}), qs, fills, T0, T0, "act", "m")
    assert a.events[-1]["refused"] is None
    body = ai.payload(a, qs, fills, {"SOL": [], "ETH": []}, {}, 24, "1h", T0)
    assert [q.get("may_act") for q in body["questions"]] == [False, None]


def test_a_position_at_act_from_r_or_with_it_off_may_still_be_managed() -> None:
    a = _acct()
    fills = _up(a, "1.2")
    assert [q.may_act for q in _q_act(a, fills)] == [True, True]
    low = _up(a, "0.2")
    off = ai.questions(a, {"SOL": PerpSide.LONG, "ETH": PerpSide.SHORT}, low, D(1), T0)
    assert all(q.may_act for q in off)
    ai.apply(a, _answer({"market": "SOL", "action": "close"}), off, low, T0, T0, "act", "m")
    assert "SOL" not in a.positions


def test_shipped_settings_hold_positions_below_one_r() -> None:
    root = Path(__file__).resolve().parents[2] / "configs"
    assert load_assistant_settings(root).ai_trade_decisions.act_from_r == D(1)


def test_only_an_account_without_a_ladder_tells_the_model_so() -> None:
    # ADR-097: the shared prompt describes the ladder; spot-perps has none.
    root = Path(__file__).resolve().parents[2] / "configs"
    for file, has_ladder in (
        ("jupiter-spot-perps.yaml", False),
        ("spot-perps-500.yaml", False),
        ("jupiter.yaml", True),
        ("jupiter-degen.yaml", True),
        ("main-500.yaml", True),
        ("degen-500.yaml", True),
    ):
        a = PaperPerpsAccount.start(load_perps_params(root, file), T0)
        body = ai.payload(a, [], {}, {}, {}, 24, "4h", T0)
        assert ("no_ladder" not in body) is has_ladder, file
        assert bool(body["ladder_r"]) is has_ladder, file
    assert "`no_ladder`" in ai.SYSTEM and "`no_ladder`" in ai_panel.ORCHESTRATOR


def test_the_no_ladder_note_reaches_the_model_and_decides_nothing() -> None:
    a = PaperPerpsAccount.start(fixture_params(stop_loss_pct_of_collateral="30"), T0)
    assert a.open("SOL", PerpSide.LONG, M, T0).approved
    p, unit = a.positions["SOL"], ai.r_unit(a, "SOL")
    assert unit is not None
    fills = {**M, "SOL": p.entry_price + 2 * unit}
    stop, size, qs = a.stop_price(p), p.size_usd, _q(a, fills)
    body = ai.payload(a, qs, fills, {"SOL": []}, {}, 24, "4h", T0)
    assert body["no_ladder"] == ai.NO_LADDER
    assert body["questions"][0]["next_tp"] is None
    ai.apply(a, _answer({"market": "SOL", "action": "hold"}), qs, fills, T0, T0, "act", "m")
    # Reason: the note is text for the model; holding and banking stay as allowed as before.
    assert a.events[-1]["refused"] is None
    assert a.stop_price(p) == stop and p.size_usd == size
    bank = {"market": "SOL", "action": "take_profit", "close_pct": 50}
    ai.apply(a, _answer(bank), qs, fills, T0, T0, "act", "m")
    assert a.events[-1]["applied"] and p.size_usd < size
