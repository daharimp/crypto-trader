"""ADR-089: coded turn exit (off by default), open-trade re-checks, and the AI pullback on
every AI-run bot. Values are TEST FIXTURES with no market meaning."""

from __future__ import annotations

import dataclasses
import json
from datetime import timedelta
from decimal import Decimal as D
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from tests.perps_support import T0, fixture_params
from tests.unit.test_perps_ai_decisions import LADDER, M
from trader.perps import ai_authority as auth
from trader.perps import ai_decisions, ai_panel
from trader.perps import position_check as pc
from trader.perps import turn_exit as te
from trader.perps.backtest import Bar
from trader.perps.math import PerpSide
from trader.perps.params import load_perps_params
from trader.perps.simulator import PaperPerpsAccount

CONFIGS = Path(__file__).parents[2] / "configs"
OK_SHORT = {"long": "RSI 40 outside 50-75", "short": "ok"}
OK_LONG = {"long": "ok", "short": "RSI 60 outside 25-50"}
NONE_OK = {"long": "volume below its 20-bar average", "short": "volume below its 20-bar average"}


def _bars(closes: list[float], vols: list[float] | None = None, opens: list[float] | None = None
          ) -> list[Bar]:  # fmt: skip
    vols = vols or [1.0] * len(closes)
    opens = opens or closes
    return [
        Bar(T0 + timedelta(hours=4 * i), D(str(o)), D(str(max(o, c))), D(str(min(o, c))),
            D(str(c)), D(str(v)))
        for i, (o, c, v) in enumerate(zip(opens, closes, vols, strict=True))
    ]  # fmt: skip


def _script(monkeypatch: Any, module: Any, answers: list[dict[str, str]]) -> None:
    it = iter(answers)
    monkeypatch.setattr(module, "setup_check", lambda bars: next(it))


# --- coded turn exit -----------------------------------------------------------------------


def test_a_turn_needs_three_confirming_bars_and_never_opens_on_its_first(monkeypatch: Any) -> None:
    _script(monkeypatch, te, [OK_SHORT, OK_SHORT, OK_SHORT, OK_SHORT])
    st: dict[str, Any] = {}
    falling = _bars([100.0] * 60 + [90.0])
    assert te.step_turn(st, PerpSide.LONG, falling, "b1") == (None, False)
    assert te.step_turn(st, PerpSide.LONG, falling, "b2") == (None, False)
    # Third confirming bar: the turn starts, but this bar may not open it (no quick flip).
    assert te.step_turn(st, PerpSide.LONG, falling, "b3") == (PerpSide.SHORT, False)
    assert te.step_turn(st, PerpSide.LONG, falling, "b4") == (PerpSide.SHORT, True)


def test_a_turn_ends_when_price_crosses_back_or_the_trend_agrees(monkeypatch: Any) -> None:
    _script(monkeypatch, te, [NONE_OK, NONE_OK, NONE_OK])
    st: dict[str, Any] = {"side": "short", "since": "b0", "streak": 3}
    # Close above its 50-bar EMA: the short turn is over.
    assert te.step_turn(st, PerpSide.LONG, _bars([100.0] * 60 + [120.0]), "b1") == (None, False)
    st = {"side": "short", "since": "b0", "streak": 3}
    # The trend rule itself turned short: an ordinary trend trade now, not a turn.
    assert te.step_turn(st, PerpSide.SHORT, _bars([100.0] * 60 + [90.0]), "b2") == (None, False)
    assert te.step_turn(st, None, _bars([100.0]), "b3") == (None, False) and st == {}


def test_turns_are_off_unless_the_setting_is_on() -> None:
    a = PaperPerpsAccount.start(fixture_params(**LADDER), T0)
    meta: dict[str, Any] = {"turns": {"SOL": {"side": "short"}}}
    targets: dict[str, PerpSide | None] = {"SOL": PerpSide.LONG}
    assert te.apply_turns(a, meta, targets, dict(targets), {}, set(), "b", T0) == set()
    assert targets == {"SOL": PerpSide.LONG} and "turns" not in meta


def test_apply_turns_exits_then_repositions_small(monkeypatch: Any) -> None:
    p = dataclasses.replace(fixture_params(**LADDER), turn_exit="stage")
    a = PaperPerpsAccount.start(p, T0)
    assert a.open("SOL", PerpSide.LONG, M, T0).approved
    bars = {"SOL": _bars([100.0] * 60 + [90.0])}
    meta: dict[str, Any] = {"turns": {"SOL": {"streak": 2}}}
    _script(monkeypatch, te, [OK_SHORT, OK_SHORT])
    targets: dict[str, PerpSide | None] = {"SOL": PerpSide.LONG}
    assert te.apply_turns(a, meta, targets, dict(targets), bars, set(), "b1", T0) == set()
    assert targets["SOL"] is None  # exit and stay flat on the turn's first bar
    assert a.events[-1]["event"] == "TURN_ON"
    targets = {"SOL": PerpSide.LONG}
    assert te.apply_turns(a, meta, targets, dict(targets), bars, set(), "b2", T0) == {"SOL"}
    assert targets["SOL"] == PerpSide.SHORT
    # A coin a slow-flip reversal already points elsewhere keeps that target.
    _script(monkeypatch, te, [OK_SHORT])
    targets = {"SOL": PerpSide.SHORT}
    trends: dict[str, PerpSide | None] = {"SOL": PerpSide.LONG}
    assert te.apply_turns(a, meta, targets, trends, bars, {"SOL"}, "b3", T0) == set()


def test_shipped_configs_keep_the_turn_exit_off() -> None:
    # Owner's card, 2026-12-18 05:04 UTC: "Keep it off, the AI handles turns".
    for f in sorted((CONFIGS / "perps").glob("*.yaml")):
        assert load_perps_params(CONFIGS, f.name).turn_exit is None, f.name


# --- open-trade re-check -------------------------------------------------------------------


def test_volume_pressure_reads_candle_direction_against_the_trade() -> None:
    bars = _bars([9, 8, 9, 8, 7, 6], vols=[1, 3, 1, 3, 3, 3], opens=[10, 9, 8, 9, 8, 7])
    # Long: up candles carried 1, down candles 13 -> 13x against.
    assert pc.volume_pressure(PerpSide.LONG, bars) == 13.0
    assert pc.volume_pressure(PerpSide.SHORT, bars) == round(1 / 13, 2)
    assert pc.volume_pressure(PerpSide.LONG, bars[:3]) is None  # too few candles


def test_position_check_flags_an_invalidated_trade(monkeypatch: Any) -> None:
    bars = _bars([9, 8, 9, 8, 7, 6], vols=[1, 3, 1, 3, 3, 3], opens=[10, 9, 8, 9, 8, 7])
    _script(monkeypatch, pc, [OK_SHORT])
    out = pc.position_check(PerpSide.LONG, bars, {"confidence": "0.80", "setup_check": "ok"})
    assert out["now"] == {"with_trade": OK_SHORT["long"], "against_trade": "ok"}
    assert len(out["flags"]) == 3  # other side confirmed, heavy volume against, entry gone
    _script(monkeypatch, pc, [OK_LONG])
    calm = _bars([10, 11, 12, 13, 14, 15], opens=[9, 10, 11, 12, 13, 14])
    assert pc.position_check(PerpSide.LONG, calm, None)["flags"] == []


def test_entries_are_recorded_once_and_dropped_when_closed(monkeypatch: Any) -> None:
    a = PaperPerpsAccount.start(fixture_params(**LADDER), T0)
    assert a.open("SOL", PerpSide.LONG, M, T0).approved
    a.confidence = {"SOL": D("0.7")}
    meta: dict[str, Any] = {}
    _script(monkeypatch, pc, [OK_LONG])
    pc.record_entries(a, meta, {"SOL": _bars([1.0] * 5)})
    assert meta["entry_setup"]["SOL"]["setup_check"] == "ok"
    pc.record_entries(a, meta, {"SOL": _bars([1.0] * 5)})  # no new call to setup_check
    assert pc.facts(meta, "SOL", PerpSide.SHORT, {}) is None
    a.close("SOL", M, T0, reason="TEST")
    pc.record_entries(a, meta, {})
    assert "entry_setup" not in meta


# --- pullback on every AI-run bot ----------------------------------------------------------


def _act_only() -> PaperPerpsAccount:
    p = dataclasses.replace(fixture_params(**LADDER), ai_decisions="act", ai_authority=None)
    return PaperPerpsAccount.start(p, T0)


def test_an_acting_account_drops_to_shadow_when_it_trails_its_copy(tmp_path: Path) -> None:
    copy = tmp_path / "perps-spot-perps-rules.json"
    copy.write_text(json.dumps({"meta": {"equity_usd": "10000"}}))
    a, meta = _act_only(), {"equity_usd": "10000"}
    auth.guard(a, meta, "spot-perps", tmp_path, T0)  # baseline
    meta["equity_usd"] = "9600"
    auth.guard(a, meta, "spot-perps", tmp_path, T0)
    assert a.params.ai_decisions == "act"  # 4 points behind: still acting
    copy.write_text(json.dumps({"meta": {"equity_usd": "10200"}}))
    auth.guard(a, meta, "spot-perps", tmp_path, T0)
    assert a.params.ai_decisions == "shadow" and meta["ai_authority"]["to"] == "shadow"
    assert a.events[-1]["ai_now"] == "shadow"
    b = _act_only()  # a restart stays in shadow for the rest of the run
    auth.guard(b, meta, "spot-perps", tmp_path, T0)
    assert b.params.ai_decisions == "shadow"


def test_guard_ignores_shadow_and_rules_only_accounts(tmp_path: Path) -> None:
    p = dataclasses.replace(fixture_params(**LADDER), ai_decisions="shadow")
    a, meta = PaperPerpsAccount.start(p, T0), {"equity_usd": "1"}
    auth.guard(a, meta, "spot-perps", tmp_path, T0)
    assert "ai_authority" not in meta


def _moonbot(cost: float, mode: str = "act") -> Any:
    from trader.meme.ai import Advisor

    adv = Advisor(mode=mode, ask=None, ledger_path=Path("/nonexistent/ledger.jsonl"), budget=0,
                  every_min=30, entry_veto=True, max_age_min=10)  # fmt: skip
    return SimpleNamespace(
        advisor=adv, ai_cost_usd=cost, p=SimpleNamespace(starting_balance_usd=D(10000))
    )


def test_moonbot_ai_shadows_once_its_calls_cost_five_percent() -> None:
    from trader.meme import ai as meme_ai

    bot = _moonbot(400.0)  # positive: what the calls gave up
    assert meme_ai._pull_back_if_behind(bot, "2026-12-18T01:00:00Z") == []
    bot.ai_cost_usd = 500.0
    rows = meme_ai._pull_back_if_behind(bot, "2026-12-18T02:00:00Z")
    assert rows[0]["type"] == "AI_AUTHORITY_REVOKED" and rows[0]["ai_now"] == "shadow"
    assert bot.advisor.acting("2026-12-18T01:59:00Z")  # calls before the pullback still count
    assert not bot.advisor.acting("2026-12-18T02:00:00Z")
    assert meme_ai._pull_back_if_behind(bot, "2026-12-18T03:00:00Z") == []  # once only
    assert meme_ai._pull_back_if_behind(_moonbot(900.0, "shadow"), "2026-12-18T02:00:00Z") == []


# --- rules-only copies inside the account's own container ----------------------------------


def test_companions_exist_only_for_the_accounts_without_a_copy_service(
    tmp_path: Path, monkeypatch: Any
) -> None:
    from trader.cli.perps import COMPANIONS, _companions

    monkeypatch.setenv("TRADER_CONFIGS_DIR", str(CONFIGS))
    monkeypatch.setenv("TRADER_DATA_DIR", str(tmp_path))
    host = SimpleNamespace(
        fetch=lambda *a: [],
        halted=lambda: False,
        signal_name="sma_stance_20_50",
        timeframe="4h",
        trend_timeframe=None,
        settle_seconds=30,
    )
    said: list[str] = []
    assert _companions("main", host, said.append) == []
    copies = _companions("spot-perps", host, said.append)
    assert [c.account for c in copies] == [COMPANIONS["spot-perps"]] and said == []
    assert copies[0].params.ai_decisions is None and copies[0].params.ai_authority is None
    assert copies[0].stamp["ai_version"] == "none"  # ADR-105


class _Copy:
    def __init__(self, error: Exception | None) -> None:
        self.account, self.error, self.cycles = "x-rules", error, 0

    def due(self, now: Any) -> bool:
        return True

    def cycle(self, now: Any) -> None:
        self.cycles += 1
        if self.error is not None:
            raise self.error


def test_a_failing_copy_never_stops_its_host() -> None:
    from trader.cli.perps import _cycle_companions
    from trader.perps.session import SessionStateError

    said: list[str] = []
    flaky, gone = _Copy(RuntimeError("feed down")), _Copy(SessionStateError("archived"))
    kept = _cycle_companions([flaky, gone], T0, said.append)
    assert kept == [flaky] and len(said) == 2
    _cycle_companions(kept, T0, said.append)
    assert len(said) == 2  # one alert per outage


@pytest.mark.parametrize("name", ["spot-perps-rules", "main-500-rules", "degen-500-rules"])
def test_copies_load_their_hosts_config(name: str, monkeypatch: Any) -> None:
    from trader.cli.perps import ACCOUNTS, COMPANIONS

    host = next(h for h, c in COMPANIONS.items() if c == name)
    assert ACCOUNTS[name][0] == ACCOUNTS[host][0]


def test_guard_compares_equities_of_the_same_bar_only(tmp_path: Path) -> None:
    copy = tmp_path / "perps-spot-perps-rules.json"
    copy.write_text(json.dumps({"meta": {"equity_usd": "10000", "last_bar": "b1"}}))
    a, meta = _act_only(), {"equity_usd": "10000", "last_bar": "b1"}
    auth.guard(a, meta, "spot-perps", tmp_path, T0)  # baseline on b1
    copy.write_text(json.dumps({"meta": {"equity_usd": "11000", "last_bar": "b2"}}))
    auth.guard(a, meta, "spot-perps", tmp_path, T0)  # copy a bar ahead: no comparison
    assert a.params.ai_decisions == "act"
    meta.update(equity_usd="10000", last_bar="b2")
    auth.guard(a, meta, "spot-perps", tmp_path, T0)  # same bar, 10 points behind
    assert a.params.ai_decisions == "shadow"


def test_moonbot_cost_grows_when_a_sold_coin_rises_and_shrinks_when_it_falls() -> None:
    from trader.meme import ai as meme_ai

    pool = SimpleNamespace(price=1.2, token="TKN")
    bot = SimpleNamespace(
        advisor=_moonbot(0.0).advisor,
        ai_cost_usd=0.0,
        ai_grade_min=60,
        ai_graded=[],
        pools={"P": pool},
        p=SimpleNamespace(starting_balance_usd=D(10000)),
        ai_pending=[
            {
                "pool": "P",
                "ts": "2026-12-18T00:00:00Z",
                "action": "close",
                "price": 1.0,
                "kind": "position",
                "usd": 1000.0,
            },
        ],  # fmt: skip
    )
    meme_ai.grade_due(bot, "P", "2026-12-18T01:00:00Z", rugged=False)
    assert bot.ai_cost_usd == pytest.approx(200.0)  # sold, then it rose 20%
    pool.price = 0.5
    bot.ai_pending = [
        {"pool": "P", "ts": "2026-12-18T01:00:00Z", "action": "close", "price": 1.0,
         "kind": "position", "usd": 1000.0},
    ]  # fmt: skip
    meme_ai.grade_due(bot, "P", "2026-12-18T02:00:00Z", rugged=False)
    assert bot.ai_cost_usd == pytest.approx(-300.0)  # then a sale before a 50% drop


def test_the_ai_is_told_that_flags_alone_do_not_close_a_trade() -> None:
    """ADR-109: every prompt that reads the flags says so, and the old verdict is gone."""
    for prompt in (ai_decisions.SYSTEM, ai_panel.ORCHESTRATOR):
        assert "never give flags alone as the reason" in prompt
        assert "the trade is invalidated" not in prompt
        assert "support banking part or tightening the stop" in prompt
