"""The panel's AI technical analyst (ADR-083): shadow reads are journaled and graded but not
shown; advise reads reach the panel as advisory facts; failures change nothing. Values are
TEST FIXTURES with no market meaning."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path
from typing import Any

from tests.perps_support import T0
from tests.unit.test_perps_ai_decisions import CFG, _acct, _up
from tests.unit.test_perps_ta_menu import _bars
from trader.perps import ai_decisions as ai
from trader.perps import ai_ta
from trader.perps.math import PerpSide


def _read(market: str = "SOL", bias: str = "long") -> dict[str, Any]:
    return {
        "market": market,
        "regime": "trending_up",
        "indicators": [{"name": "adx", "why": "strong"}, {"name": "vwap_dist_atr"}],
        "bias": bias,
        "conviction": 2,
        "support": 95.0,
        "read": "trend holds above VWAP",
    }


def _raw(answers: list[Any], seen: list[dict[str, Any]]) -> Any:
    def raw(system: str, payload: dict[str, Any], models: list[str], schema: Any) -> Any:
        seen.append(payload)
        a = answers.pop(0)
        if a is None:
            return None, "m", 1, "provider error"
        return schema.model_validate(a), "ta-model", 1, ""

    return raw


def _cfg(mode: str, every_bar: bool = False) -> ai.AiTradeDecisions:
    panel = ai.PanelSettings(
        ta_analyst=ai_ta.TaSettings(mode=mode, models=["m"], every_bar=every_bar)
    )  # type: ignore[arg-type]
    return CFG.model_copy(update={"panel": panel, "daily_call_budget": {"main": 10}})


def test_analyst_caches_one_read_per_bar_and_keeps_asked_tuning(tmp_path: Path) -> None:
    seen: list[dict[str, Any]] = []
    answer = {"reads": [_read(), _read("NOPE")], "tuning": {"rsi_bars": 7}, "tuning_why": "fast"}
    run = ai_ta.make_analyst(
        _raw([answer, {"reads": [_read()]}], seen),
        ai_ta.TaSettings(models=["m"]),
        lambda now: None,
        tmp_path,
    )
    bars = {"SOL": _bars([100.0 + i for i in range(80)])}
    bar = bars["SOL"][-1].open_time_utc
    first = run(bars, "1h", bar, T0, None)
    assert first.reads is not None and set(first.reads) == {"SOL"} and first.calls_made == 1
    assert seen[0]["tuning"]["rsi_bars"] == 14 and "menu" in seen[0]
    again = run(bars, "1h", bar, T0, None)
    assert again.calls_made == 0 and again.reads == first.reads and len(seen) == 1
    run(bars, "1h", bar + timedelta(hours=1), T0, None)  # next bar asks again
    assert len(seen) == 2 and seen[1]["tuning"]["rsi_bars"] == 7


def test_shadow_reads_are_journaled_but_never_shown_to_the_panel(tmp_path: Path) -> None:
    a = _acct()
    fills = _up(a, "1.2")
    meta: dict[str, Any] = {}
    bars = {"SOL": _bars([100.0 + i for i in range(80)]), "ETH": _bars([2000.0] * 80)}
    seen_ta: list[dict[str, Any]] = []
    run = ai_ta.make_analyst(
        _raw([{"reads": [_read()]}], seen_ta),
        ai_ta.TaSettings(models=["m"]),
        lambda now: None,
        tmp_path,
    )
    asked: list[dict[str, Any]] = []

    def ask(system: str, payload: dict[str, Any]) -> Any:
        asked.append(payload)
        return ai.AiAnswer(calls=[]), "m", 1, ""

    targets = {"SOL": PerpSide.LONG, "ETH": None}
    ai.step(
        a, ask, _cfg("shadow"), "act", "main", targets, fills, bars, {}, "1h", T0, T0, meta, run
    )
    assert "ta_read" not in asked[0]
    (read,) = [e for e in a.events if e["event"] == "TA_READ"]
    assert read["market"] == "SOL" and read["mode"] == "shadow" and read["bias"] == "long"
    assert read["indicators"] == ["adx", "vwap_dist_atr"] and read["unknown_indicators"] == []
    assert meta["ai_calls"]["calls"] == 2 and len(meta["ta_pending"]) == 1
    assert "SOL" in a.positions  # nothing changed by the read


def test_advise_mode_hands_the_read_to_the_panel(tmp_path: Path) -> None:
    a = _acct()
    bars = {"SOL": _bars([100.0 + i for i in range(80)]), "ETH": _bars([2000.0] * 80)}
    run = ai_ta.make_analyst(
        _raw([{"reads": [_read()]}], []), ai_ta.TaSettings(models=["m"]), lambda now: None, tmp_path
    )
    asked: list[dict[str, Any]] = []

    def ask(system: str, payload: dict[str, Any]) -> Any:
        asked.append(payload)
        return ai.AiAnswer(calls=[]), "m", 1, ""

    targets = {"SOL": PerpSide.LONG, "ETH": None}
    ai.step(
        a,
        ask,
        _cfg("advise"),
        "act",
        "main",
        targets,
        _up(a, "1.2"),
        bars,
        {},
        "1h",
        T0,
        T0,
        {},
        run,
    )
    sol = asked[0]["ta_read"]["reads"]["SOL"]
    assert sol["bias"] == "long" and sol["indicators"] == ["adx", "vwap_dist_atr"]
    assert "never justifies a bigger position" in asked[0]["ta_read"]["note"]


def test_every_bar_reads_without_a_question_and_a_failure_changes_nothing(tmp_path: Path) -> None:
    a = _acct()
    fills = _up(a, "0.2")  # nothing to ask the decider
    bars = {"SOL": _bars([100.0 + i for i in range(80)])}
    run = ai_ta.make_analyst(
        _raw([None], []), ai_ta.TaSettings(models=["m"]), lambda now: None, tmp_path
    )

    def ask(system: str, payload: dict[str, Any]) -> Any:
        raise AssertionError("decider must not be asked")

    meta: dict[str, Any] = {}
    targets: dict[str, PerpSide | None] = {"SOL": PerpSide.LONG}
    ai.step(
        a,
        ask,
        _cfg("shadow", every_bar=True),
        "act",
        "main",
        targets,
        fills,
        bars,
        {},
        "1h",
        T0,
        T0,
        meta,
        run,
    )
    assert a.events[-1]["event"] == "TA_READ_SKIPPED" and "provider" in a.events[-1]["reason"]
    assert meta["ai_calls"]["calls"] == 1 and "SOL" in a.positions
    # off: no read at all
    ai.step(
        a,
        ask,
        _cfg("off", every_bar=True),
        "act",
        "main",
        targets,
        fills,
        bars,
        {},
        "1h",
        T0,
        T0,
        meta,
        run,
    )
    assert meta["ai_calls"]["calls"] == 1


def test_reads_are_graded_in_atrs_and_indicators_share_the_verdict() -> None:
    p = {"bias": "long", "price": 100.0, "atr": 1.0}
    up = _bars([100.0, 101.0, 102.0, 103.0])  # +3 over 4 bars: 3 / (1 * 2) = 1.5 units
    assert ai_ta.grade(p, up) == ("right", 1.5)
    assert ai_ta.grade({**p, "bias": "short"}, up)[0] == "wrong"
    assert ai_ta.grade({**p, "bias": "neutral"}, up)[0] == "wrong"
    flat = _bars([100.0, 100.2, 99.9, 100.1])
    assert ai_ta.grade(p, flat)[0] == "neutral"
    assert ai_ta.grade({**p, "bias": "neutral"}, flat)[0] == "right"

    a = _acct()
    series = _bars([100.0 + i for i in range(10)])

    def pend(i: int, price: float, names: list[str]) -> dict[str, Any]:
        bar = series[i].open_time_utc.isoformat()
        return {"bar": bar, "market": "SOL", "bias": "long", "regime": "trending_up",
                "conviction": 2, "indicators": names, "price": price, "atr": 1.0}  # fmt: skip

    meta: dict[str, Any] = {"ta_pending": [pend(2, 102.0, ["adx", "rsi"]), pend(8, 108.0, ["adx"])]}
    assert ai_ta.grade_due(a, meta, {"SOL": series}, 4, T0) == 1
    assert len(meta["ta_pending"]) == 1  # the later read waits for its bars
    rec = ai_ta.track_record(meta, 4, "1h")
    assert rec is not None and rec["by_indicator"]["adx"]["right"] == 1
    assert rec["by_indicator"]["rsi"]["right"] == 1 and rec["by_bias"]["long"]["right"] == 1
    assert a.events[-1]["event"] == "TA_READ_GRADED" and a.events[-1]["verdict"] == "right"
    assert ai_ta.track_record({}, 4, "1h") is None


def test_shipped_config_runs_the_analyst_in_shadow() -> None:
    from trader.perps.review_agents import load_assistant_settings

    shipped = Path(__file__).resolve().parents[2] / "configs"
    ta = load_assistant_settings(shipped).ai_trade_decisions.panel.ta_analyst
    # ADR-086: paid Flash-Lite first, a free model last as the fallback.
    assert ta.mode == "shadow" and ta.models and ta.models[-1].endswith(":free")
    assert "flash-lite" in ta.models[0]


def test_a_broken_cache_or_state_never_stops_the_cycle(tmp_path: Path) -> None:
    import json

    a = _acct()
    bars = {"SOL": _bars([100.0 + i for i in range(80)])}
    bar = bars["SOL"][-1].open_time_utc.isoformat()
    junk = {"bar": bar, "reads": {"SOL": "junk"}, "tuning": "not a dict"}
    (tmp_path / "ai-ta-1h.json").write_text(json.dumps(junk))
    seen: list[dict[str, Any]] = []
    run = ai_ta.make_analyst(
        _raw([{"reads": [_read()]}], seen), ai_ta.TaSettings(models=["m"]), lambda n: None, tmp_path
    )
    meta: dict[str, Any] = {
        "ta_pending": [
            {"bar": "2026-01-01T00:00:00", "market": "SOL", "bias": "long", "price": 1, "atr": 1},
            {"market": "SOL"},
            {"bar": bar, "market": "SOL", "bias": "long", "price": 1, "atr": 0, "indicators": []},
        ]
    }
    targets: dict[str, PerpSide | None] = {"SOL": PerpSide.LONG}
    cfg = _cfg("shadow", every_bar=True)

    def ask(system: str, payload: dict[str, Any]) -> Any:
        raise AssertionError("decider must not be asked")

    ai.step(a, ask, cfg, "act", "main", targets, _up(a, "0.2"), bars, {}, "1h", T0, T0, meta, run)
    assert len(seen) == 1 and seen[0]["tuning"]["rsi_bars"] == 14  # junk read = cache miss
    assert [e["event"] for e in a.events].count("TA_READ") == 1

    def boom(*args: Any) -> Any:
        raise RuntimeError("bug")

    ai.step(a, ask, cfg, "act", "main", targets, _up(a, "0.2"), bars, {}, "1h", T0, T0, meta, boom)
    assert a.events[-1]["event"] == "TA_READ_SKIPPED" and "RuntimeError" in a.events[-1]["reason"]
    assert ai_ta.grade({"bias": "long", "price": 1, "atr": 0}, bars["SOL"]) == ("neutral", 0.0)


def test_partial_cache_hit_asks_only_for_missing_coins(tmp_path: Path) -> None:
    seen: list[dict[str, Any]] = []
    answers = [{"reads": [_read("SOL")]}, {"reads": [_read("ETH", "short")]}]
    run = ai_ta.make_analyst(
        _raw(answers, seen), ai_ta.TaSettings(models=["m"]), lambda n: None, tmp_path
    )
    sol = {"SOL": _bars([100.0 + i for i in range(80)])}
    bar = sol["SOL"][-1].open_time_utc
    run(sol, "1h", bar, T0, None)
    both = {**sol, "ETH": _bars([2000.0 - i for i in range(80)])}
    res = run(both, "1h", bar, T0, None)
    assert set(seen[1]["menu"]) == {"ETH"} and res.reads is not None
    assert res.reads["SOL"]["bias"] == "long" and res.reads["ETH"]["bias"] == "short"
    assert run(both, "1h", bar, T0, None).calls_made == 0  # both now cached


def test_analyst_leaves_the_last_fifth_of_the_budget_to_the_decider(tmp_path: Path) -> None:
    a = _acct()
    bars = {"SOL": _bars([100.0 + i for i in range(80)])}
    seen: list[dict[str, Any]] = []
    run = ai_ta.make_analyst(
        _raw([], seen), ai_ta.TaSettings(models=["m"]), lambda n: None, tmp_path
    )
    meta: dict[str, Any] = {"ai_calls": {"day": T0.date().isoformat(), "calls": 8}}  # of 10
    targets: dict[str, PerpSide | None] = {"SOL": PerpSide.LONG}

    def ask(system: str, payload: dict[str, Any]) -> Any:
        return ai.AiAnswer(calls=[]), "m", 1, ""

    cfg = _cfg("shadow", every_bar=True)
    ai.step(a, ask, cfg, "act", "main", targets, _up(a, "0.2"), bars, {}, "1h", T0, T0, meta, run)
    assert seen == [] and not [e for e in a.events if e["event"].startswith("AI_DECISION")]


def test_bad_levels_and_free_text_indicators_do_not_lose_the_answer() -> None:
    r = ai_ta.CoinRead.model_validate(
        {"market": "SOL", "regime": "weird", "bias": "long", "conviction": 9, "support": 0}
    )
    assert r.support is None and r.conviction == 3
    a = _acct()
    series = _bars([100.0 + i for i in range(10)])
    p = {"bar": series[0].open_time_utc.isoformat(), "market": "SOL", "bias": "long",
         "indicators": ["adx", "my gut"], "price": 100.0, "atr": 1.0}  # fmt: skip
    meta: dict[str, Any] = {"ta_pending": [p]}
    ai_ta.grade_due(a, meta, {"SOL": series}, 4, T0)
    assert set(meta["ta_memory"]["by_indicator"]) == {"adx"}
