"""ADR-078: the AI step on Moonbot (paper only), with a scripted model."""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest

from tests.unit.test_moonbot import _bot, _hot, _launch, _resolved, _run, _snap, _t
from trader.meme.ai import Advisor, MemeAnswer, MemeCall, _pct, market_view
from trader.meme.moonbot import Moonbot
from trader.meme.params import load_moonbot_params


class Model:
    """Answers with scripted calls and records what it was asked."""

    def __init__(self, *answers: list[dict[str, Any]] | None) -> None:
        self.answers = list(answers)
        self.asked: list[dict[str, Any]] = []

    def __call__(self, system: str, payload: dict[str, Any]) -> Any:
        self.asked.append(payload)
        calls = self.answers.pop(0) if self.answers else []
        if calls is None:
            return None, "m", 1, "provider error"
        return MemeAnswer(calls=[MemeCall(**c) for c in calls]), "m", 1, ""


def _advisor(tmp_path: Path, model: Model | None, mode: str = "act", **kw: Any) -> Advisor:
    tmp_path.mkdir(parents=True, exist_ok=True)
    args: dict[str, Any] = {
        "mode": mode,
        "ask": model,
        "ledger_path": tmp_path / "ai.jsonl",
        "budget": 50,
        "every_min": 30,
        "entry_veto": True,
        "max_age_min": 10_000_000,  # Reason: synthetic events are dated 2026-12-15
        "live": True,
    }
    args.update(kw)
    return Advisor(**args)


def _ai_bot(tmp_path: Path, adv: Advisor) -> Moonbot:
    return Moonbot(load_moonbot_params(_resolved(tmp_path)), advisor=adv, ai_grade_min=60)


def _types(rows: list[dict[str, Any]]) -> list[str]:
    return [r["type"] for r in rows]


def test_without_an_advisor_nothing_changes(tmp_path: Path) -> None:
    rows = _run(_bot(tmp_path), _launch() + [_snap("P1", "T1", 26, 1.3)])
    assert "AI_DECISION" not in _types(rows)


def test_an_entry_skip_vetoes_the_buy(tmp_path: Path) -> None:
    model = Model([{"pool": "P1", "action": "skip", "reason": "sells leading"}])
    bot = _ai_bot(tmp_path, _advisor(tmp_path, model))
    rows = _run(bot, _launch() + [_snap("P1", "T1", 26, 1.3), _hot("P1", "T1", 27, 1.3)])
    decision = next(r for r in rows if r["type"] == "AI_DECISION")
    assert decision["action"] == "skip" and decision["applied"] and decision["kind"] == "entry"
    assert "OPENED" not in _types(rows) and bot.positions == {}
    assert model.asked[0]["entry"]["pool"] == "P1" and "checks_passed" in model.asked[0]["entry"]


def test_an_entry_hold_lets_it_buy_and_shadow_never_acts(tmp_path: Path) -> None:
    bot = _ai_bot(tmp_path, _advisor(tmp_path, Model([{"pool": "P1", "action": "hold"}])))
    assert "OPENED" in _types(_run(bot, _launch() + [_snap("P1", "T1", 26, 1.3)]))

    shadow = _advisor(tmp_path / "s", Model([{"pool": "P1", "action": "skip"}]), mode="shadow")
    bot = _ai_bot(tmp_path, shadow)
    rows = _run(bot, _launch() + [_snap("P1", "T1", 26, 1.3)])
    decision = next(r for r in rows if r["type"] == "AI_DECISION")
    assert not decision["applied"] and "OPENED" in _types(rows)


def _held(tmp_path: Path, *position_answers: list[dict[str, Any]] | None) -> tuple[Moonbot, Model]:
    model = Model([{"pool": "P1", "action": "hold"}], *position_answers)
    bot = _ai_bot(tmp_path, _advisor(tmp_path, model))
    _run(bot, _launch() + [_snap("P1", "T1", 26, 1.0)])
    assert "P1" in bot.positions
    return bot, model


def test_close_exits_at_the_next_snapshot_not_the_asking_one(tmp_path: Path) -> None:
    bot, model = _held(tmp_path, [{"pool": "P1", "action": "close", "reason": "liq falling"}])
    asked = _run(bot, [_snap("P1", "T1", 30, 1.1)])
    assert [r["action"] for r in asked if r["type"] == "AI_DECISION"] == ["close"]
    assert "P1" in bot.positions  # Reason: no lookahead, the fill is the next price
    closed = _run(bot, [_snap("P1", "T1", 31, 1.05)])
    assert closed[0]["reason"] == "ai_exit" and closed[0]["price"] == 1.05
    assert model.asked[1]["positions"][0]["pool"] == "P1"


def test_take_profit_sells_part_and_tighten_only_moves_up(tmp_path: Path) -> None:
    bot, _ = _held(tmp_path, [{"pool": "P1", "action": "take_profit", "close_pct": 40}])
    pos = bot.positions["P1"]
    before = pos.tokens
    _run(bot, [_snap("P1", "T1", 30, 1.2)])
    rows = _run(bot, [_snap("P1", "T1", 31, 1.2)])
    assert _types(rows) == ["TAKE_PROFIT"] and pos.tokens == pytest.approx(before * 0.6)

    bot, _ = _held(
        tmp_path / "b",
        [
            {"pool": "P1", "action": "tighten_stop", "stop_price": 0.1},  # below: refused
        ],
    )
    old = bot.positions["P1"].stop_price
    rows = _run(bot, [_snap("P1", "T1", 30, 1.2)])
    d = next(r for r in rows if r["type"] == "AI_DECISION")
    assert not d["applied"] and "only move up" in d["refused"]
    assert bot.positions["P1"].stop_price == old


def test_a_good_tighten_applies_and_one_too_close_is_refused(tmp_path: Path) -> None:
    bot, _ = _held(
        tmp_path,
        [{"pool": "P1", "action": "tighten_stop", "stop_price": 1.0}],
        [{"pool": "P1", "action": "tighten_stop", "stop_price": 1.39}],
    )
    _run(bot, [_snap("P1", "T1", 30, 1.2)])
    assert bot.positions["P1"].stop_price == 1.0
    rows = _run(bot, [_snap("P1", "T1", 61, 1.4)])
    d = next(r for r in rows if r["type"] == "AI_DECISION")
    assert "within" in d["refused"] and bot.positions["P1"].stop_price == 1.0


def test_positions_are_asked_at_most_every_every_min(tmp_path: Path) -> None:
    bot, model = _held(tmp_path, [], [])
    for m in range(27, 60):
        _run(bot, [_snap("P1", "T1", m, 1.1)])
    # The entry, then position reviews at minute 27 and 57 (30 minutes apart), not every minute.
    assert len(model.asked) == 3


def test_a_failed_answer_or_used_budget_leaves_the_rules_alone(tmp_path: Path) -> None:
    bot, model = _held(tmp_path, None)
    rows = _run(bot, [_snap("P1", "T1", 30, 1.1)])
    assert "AI_DECISION" not in _types(rows) and "P1" in bot.positions

    model = Model()
    bot = _ai_bot(tmp_path, _advisor(tmp_path / "x", model, budget=0))
    assert "OPENED" in _types(_run(bot, _launch() + [_snap("P1", "T1", 26, 1.3)]))
    assert model.asked == []


def test_a_restart_replays_saved_answers_without_asking(tmp_path: Path) -> None:
    events = _launch() + [_snap("P1", "T1", 26, 1.0), _snap("P1", "T1", 30, 1.1)]
    events.append(_snap("P1", "T1", 31, 1.05))
    model = Model([{"pool": "P1", "action": "hold"}], [{"pool": "P1", "action": "close"}])
    live = _run(_ai_bot(tmp_path, _advisor(tmp_path, model)), events)

    silent = Model()
    replay_adv = _advisor(tmp_path, silent, live=False)
    replay = _run(_ai_bot(tmp_path, replay_adv), events)
    assert silent.asked == [] and replay == live
    assert next(r for r in replay if r["type"] == "CLOSED")["reason"] == "ai_exit"


def test_calls_are_graded_and_the_record_reaches_the_model(tmp_path: Path) -> None:
    bot, model = _held(tmp_path, [{"pool": "P1", "action": "hold"}], [])
    _run(bot, [_snap("P1", "T1", 30, 1.0)])
    rows = _run(bot, [_snap("P1", "T1", 91, 1.2)])  # 61 minutes later, up 20%
    graded = [r for r in rows if r["type"] == "AI_DECISION_GRADED"]
    assert {(g["action"], g["verdict"]) for g in graded} >= {("hold", "right")}
    assert model.asked[-1]["your_track_record"]["hold"]["right"] >= 1
    assert bot.summary()["ai_record"]["hold"]["right"] >= 1


def test_the_ledger_is_saved_as_json_lines(tmp_path: Path) -> None:
    _held(tmp_path)
    lines = [json.loads(x) for x in (tmp_path / "ai.jsonl").read_text().splitlines()]
    kinds = [x["kind"] for x in lines]
    assert "entry" in kinds and "calls_used" in kinds
    assert datetime.fromisoformat(next(x for x in lines if x["kind"] == "entry")["ts"]) == (
        datetime.fromisoformat(_t(25))
    )


def test_run_reports_ai_off_when_settings_are_missing(_isolated_data: Path, tmp_path: Path) -> None:
    from typer.testing import CliRunner

    from trader.cli.main import app

    (_isolated_data / "meme" / "recorder").mkdir(parents=True)
    r = CliRunner().invoke(
        app,
        [
            "meme",
            "moonbot",
            "run",
            "--config",
            str(_resolved(tmp_path)),
            "--polls",
            "1",
            "--poll-s",
            "0",
        ],
    )
    assert r.exit_code == 0, r.output
    assert "AI off" in r.output


def _tighten_grade(tmp_path: Path, path: list[tuple[int, float]]) -> str:
    bot, _ = _held(tmp_path, [{"pool": "P1", "action": "tighten_stop", "stop_price": 1.0}], [])
    _run(bot, [_snap("P1", "T1", 30, 1.2)])
    rows: list[dict[str, Any]] = []
    for minute, price in path:
        rows += _run(bot, [_snap("P1", "T1", minute, price)])
    graded = [r for r in rows if r["type"] == "AI_DECISION_GRADED"]
    return next(g["verdict"] for g in graded if g["action"] == "tighten_stop")


def test_a_tightened_stop_never_reached_is_neutral_even_if_the_price_ran(tmp_path: Path) -> None:
    # Reason: the 2026-12-17 Moonbot record called three unhit tightens "wrong" (ADR-078 amend.)
    assert _tighten_grade(tmp_path, [(60, 1.3), (91, 1.4)]) == "neutral"


def test_a_tightened_stop_that_was_hit_is_right_when_the_price_stays_below(tmp_path: Path) -> None:
    assert _tighten_grade(tmp_path, [(60, 0.95), (91, 0.8)]) == "right"


def test_a_tightened_stop_that_was_hit_is_wrong_when_the_price_recovers(tmp_path: Path) -> None:
    assert _tighten_grade(tmp_path, [(60, 0.95), (91, 1.4)]) == "wrong"


def test_percentages_carry_their_sign_so_a_small_share_is_not_read_as_a_large_one(
    tmp_path: Path,
) -> None:
    # ADR-112: 0.74 (percent) was read as 74% on 12 coins; the gate already refuses over 30%.
    bot, model = _held(tmp_path, [])
    bot.pools["P1"].safety = {"top10_pct_ex_pools": 0.74, "insider_networks": 0}
    _run(bot, [_snap("P1", "T1", 30, 1.1)])
    view = model.asked[1]["positions"][0]
    assert view["top10_holders_pct"] == "0.74%"
    assert view["pnl_pct"].endswith("%") and view["left_pct_of_opening_size"] == "100%"
    assert model.asked[0]["entry"]["top10_holders_pct"].endswith("%")


@pytest.mark.parametrize(
    ("raw", "shown"),
    [(0.74, "0.74%"), (74, "74%"), (-3.25, "-3.25%"), (12345.6, "12345.6%"), (0.0, "0%")],
)
def test_pct_is_plain_text_with_a_sign(raw: float, shown: str) -> None:
    assert _pct(raw) == shown


def test_an_unknown_percentage_stays_unknown(tmp_path: Path) -> None:
    bot, _ = _held(tmp_path)
    bot.pools["P1"].safety = None
    assert market_view(bot.pools["P1"])["top10_holders_pct"] is None and _pct("n/a") is None
