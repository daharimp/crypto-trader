"""Four-AI panel behind the AI step (ADR-061): decider, challenger, macro, orchestrator."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

from trader.perps import ai_news
from trader.perps.ai_decisions import SYSTEM, AiAnswer, PanelSettings
from trader.perps.ai_panel import CHALLENGER, MACRO, ORCHESTRATOR, Challenge, MacroView, make_ask

NOW = datetime(2026, 12, 11, 12, tzinfo=UTC)
CFG = PanelSettings(
    enabled=True,
    panel_on="always",
    challenger_models=["c"],
    orchestrator_models=["o"],
    macro_models=["m"],
)
PAYLOAD = {"questions": [{"market": "SOL", "kind": "position"}]}


class Models:
    """Fake model client: answers by role, records every request."""

    def __init__(self, decider: str = "close", orchestrator: str | None = "hold") -> None:
        self.decider, self.orchestrator = decider, orchestrator
        self.seen: list[tuple[str, dict[str, Any]]] = []

    def __call__(
        self, system: str, payload: dict[str, Any], models: list[str], schema: Any
    ) -> tuple[Any, str, int, str]:
        role = {MACRO: "macro", CHALLENGER: "challenger", ORCHESTRATOR: "orchestrator"}.get(
            system, "decider"
        )
        self.seen.append((role, payload))
        if role == "macro":
            view = MacroView(regime="risk_off", confidence=0.6, summary="rates up")
            return view, "m", 1, ""
        if role == "challenger":
            obj = {"market": "SOL", "objection": "trend intact", "strength": 3}
            return Challenge.model_validate({"objections": [obj]}), "c", 1, ""
        action = self.decider if role == "decider" else self.orchestrator
        if action is None:
            return None, "o", 2, "empty answer"
        return (
            AiAnswer.model_validate({"calls": [{"market": "SOL", "action": action}]}),
            role,
            1,
            "",
        )


def _news() -> dict[str, Any]:
    return {"headlines": [{"title": "SEC delays ETF"}], "fear_greed": [{"value": "20"}]}


def test_full_panel_orchestrator_decides_with_objections_and_macro(tmp_path: Path) -> None:
    m = Models()
    ask = make_ask(m, ["d"], CFG, tmp_path / "macro.json", _news, lambda: NOW)
    answer, who, calls, _ = ask("sys", PAYLOAD)
    assert answer is not None and answer.calls[0].action == "hold"  # orchestrator overrode
    assert [r for r, _ in m.seen] == ["macro", "decider", "challenger", "orchestrator"]
    assert calls == 4 and who.startswith("panel:")
    orch = m.seen[-1][1]
    assert orch["objections"][0]["strength"] == 3 and orch["macro"]["regime"] == "risk_off"
    assert orch["proposal"][0]["action"] == "close"


def test_every_model_is_told_the_current_time(tmp_path: Path) -> None:
    # ADR-110: on Dec 30 the AI waited at 20:06 UTC for Fed minutes that came out at 19:00 UTC.
    m = Models()
    pacific = datetime(2026, 12, 30, 12, 6, tzinfo=timezone(timedelta(hours=-8)))
    make_ask(m, ["d"], CFG, tmp_path / "macro.json", _news, lambda: pacific)("s", PAYLOAD)
    told = {role: p.get("now_utc") for role, p in m.seen}
    assert told == dict.fromkeys(
        ("macro", "decider", "challenger", "orchestrator"), "2026-12-30T20:06Z"
    )
    assert "now_utc" not in PAYLOAD  # the caller's facts are not changed


def test_the_time_is_given_without_a_macro_view_and_the_prompts_explain_it(tmp_path: Path) -> None:
    def down() -> dict[str, Any]:
        raise RuntimeError("down")

    m = Models()
    make_ask(m, ["d"], CFG, tmp_path / "x.json", down, lambda: NOW)("s", PAYLOAD)
    assert "macro" not in m.seen[0][1] and m.seen[0][1]["now_utc"] == "2026-12-11T12:00Z"
    for prompt in (SYSTEM, MACRO, CHALLENGER, ORCHESTRATOR):
        assert "`now_utc` is the" in prompt


def test_macro_view_is_cached_between_decisions(tmp_path: Path) -> None:
    m = Models()
    times = iter([NOW, NOW + timedelta(hours=1), NOW + timedelta(hours=5)])
    ask = make_ask(m, ["d"], CFG, tmp_path / "macro.json", _news, lambda: next(times))
    for _ in range(3):
        ask("sys", PAYLOAD)
    assert [r for r, _ in m.seen].count("macro") == 2  # fresh, cached, refreshed after 4h


def test_all_holds_skip_the_panel_when_it_runs_only_on_acting_calls(tmp_path: Path) -> None:
    m = Models(decider="hold")
    cfg = CFG.model_copy(update={"panel_on": "acting"})
    _, who, calls, _ = make_ask(m, ["d"], cfg, tmp_path / "x.json", _news, lambda: NOW)(
        "s", PAYLOAD
    )
    assert [r for r, _ in m.seen] == ["macro", "decider"] and calls == 2 and "no panel" in who


def test_failures_fall_back_to_the_decider_or_to_nothing(tmp_path: Path) -> None:
    m = Models(orchestrator=None)

    def no_news() -> dict[str, Any]:
        raise RuntimeError("down")

    answer, who, calls, _ = make_ask(m, ["d"], CFG, tmp_path / "x.json", no_news, lambda: NOW)(
        "s", PAYLOAD
    )
    assert answer is not None and answer.calls[0].action == "close"  # decider's call stands
    assert "orchestrator failed" in who and "macro" not in m.seen[0][1]
    assert calls == 4
    m2 = Models(decider="hold")
    off = make_ask(m2, ["d"], PanelSettings(), tmp_path / "y.json", _news, lambda: NOW)
    off("s", PAYLOAD)
    assert [r for r, _ in m2.seen] == ["decider"]  # panel off: one request as before


def test_fetch_news_keeps_what_answers_and_fails_when_nothing_does(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fake(url: str) -> Any:
        if "gdelt" in url:
            return {"articles": [{"title": "Fed holds rates", "domain": "x.com", "seendate": "1"}]}
        raise OSError("down")

    monkeypatch.setattr(ai_news, "_get", fake)
    out = ai_news.fetch_news()
    assert out == {"headlines": [{"title": "Fed holds rates", "source": "x.com", "seen": "1"}]}

    def dead(url: str) -> Any:
        raise OSError("down")

    monkeypatch.setattr(ai_news, "_get", dead)
    with pytest.raises(RuntimeError):
        ai_news.fetch_news()
