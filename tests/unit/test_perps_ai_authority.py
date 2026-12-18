"""Full AI authority (ADR-087): cut at any R, reopen only on a confirmed setup, no quick flip.
Values are TEST FIXTURES with no market meaning."""

from __future__ import annotations

import dataclasses
import json
from datetime import timedelta
from decimal import Decimal as D
from pathlib import Path
from typing import Any

import pytest

from tests.perps_support import T0, fixture_params
from tests.unit.test_perps_ai_decisions import LADDER, M
from trader.perps import ai_authority as auth
from trader.perps import ai_decisions as ai
from trader.perps.backtest import Bar
from trader.perps.math import PerpSide
from trader.perps.simulator import PaperPerpsAccount


def _acct(full: bool = True) -> PaperPerpsAccount:
    p = fixture_params(**LADDER)
    p = dataclasses.replace(p, ai_decisions="act", ai_authority="full" if full else None)
    a = PaperPerpsAccount.start(p, T0)
    assert a.open("SOL", PerpSide.LONG, M, T0).approved
    return a


def _answer(*calls: dict[str, Any]) -> ai.AiAnswer:
    return ai.AiAnswer.model_validate({"calls": list(calls)})


def _qs(a: PaperPerpsAccount, full: bool = True) -> list[ai.Question]:
    targets = {"SOL": PerpSide.LONG, "ETH": None}
    return ai.questions(a, targets, M, D(1), T0, act_from_r=D(1), full=full)


def test_full_authority_asks_every_bar_and_about_flat_coins() -> None:
    a = _acct()
    assert _qs(a, full=False) == []  # Reason: below 1R and no entry: nothing asked (ADR-076)
    qs = _qs(a)
    assert [(q.market, q.kind, q.may_act) for q in qs] == [
        ("SOL", "position", True),
        ("ETH", "flat", True),
    ]


def test_a_losing_position_may_be_cut_with_full_authority() -> None:
    a = _acct()
    ai.apply(a, _answer({"market": "SOL", "action": "close"}), _qs(a), M, T0, T0, "act", "m")
    assert "SOL" not in a.positions
    assert a.events[-1]["applied"] is True


OK = {"ETH": {"long": "ok", "short": "ok"}, "SOL": {"long": "ok", "short": "ok"}}


def _bars(closes: list[float], vol_last: float = 2.0) -> list[Bar]:
    out = []
    for i, c in enumerate(closes):
        v, x = (vol_last if i == len(closes) - 1 else 1.0), D(str(c))
        out.append(Bar(T0 + timedelta(hours=i), x, x, x, x, D(str(v))))
    return out


def test_there_is_no_flip_call_only_close_then_a_confirmed_open() -> None:
    a = _acct()
    ai.apply(a, _answer({"market": "SOL", "action": "close"}), _qs(a), M, T0, T0, "act", "m")
    assert "SOL" not in a.positions
    with pytest.raises(ValueError):
        ai.AiAnswer.model_validate({"calls": [{"market": "SOL", "action": "flip"}]})


def test_open_on_a_flat_coin_needs_a_side_a_confirmed_setup_and_full_authority() -> None:
    a = _acct()
    steer: dict[str, PerpSide] = {}
    qs = _qs(a)
    ai.apply(a, _answer({"market": "ETH", "action": "open"}), qs, M, T0, T0, "act", "m", steer, OK)
    assert a.events[-1]["refused"] == "open needs side" and steer == {}
    call = {"market": "ETH", "action": "open", "side": "short"}
    weak = {"ETH": {"long": "ok", "short": "RSI 62 outside 25-50"}}
    ai.apply(a, _answer(call), qs, M, T0, T0, "act", "m", steer, weak)
    assert a.events[-1]["refused"] == "setup not confirmed: RSI 62 outside 25-50"
    ai.apply(a, _answer(call), qs, M, T0, T0, "act", "m", steer, OK)
    assert steer == {"ETH": PerpSide.SHORT}
    assert a.events[-1]["side"] == "short"  # graded on the side the AI chose

    limited = _acct(full=False)
    q = [ai.Question("ETH", "flat", PerpSide.LONG)]
    ai.apply(limited, _answer(call), q, M, T0, T0, "act", "m", None, OK)
    assert "not allowed" in limited.events[-1]["refused"]


def test_no_quick_flip_a_coin_closed_this_bar_cannot_be_reopened() -> None:
    a = _acct()
    steer: dict[str, PerpSide] = {}
    call = {"market": "ETH", "action": "open", "side": "short"}
    ai.apply(a, _answer(call), _qs(a), M, T0, T0, "act", "m", steer, OK, {"ETH"})
    assert a.events[-1]["refused"] == "no quick flip: this coin was closed this bar"
    assert steer == {}


def test_setup_check_reads_volume_rsi_and_momentum() -> None:
    # A base, then a steady climb with pullbacks: RSI about 66, MACD histogram up.
    rising = [
        100 + ((i - 40) ** 2 * 0.02 if i > 40 else 0) + (1.5 if i % 2 else 0) for i in range(60)
    ]
    ok = auth.setup_check(_bars(rising))
    assert ok["long"] == "ok" and "RSI" in ok["short"] and "momentum" in ok["short"]
    # A runaway move (RSI past 75) is not a good setup either.
    stretched = [100 + ((i - 40) ** 2 * 0.02 if i > 40 else 0) for i in range(60)]
    assert "RSI" in auth.setup_check(_bars(stretched))["long"]
    quiet = auth.setup_check(_bars(rising, vol_last=0.5))
    assert "volume" in quiet["long"] and "volume" in quiet["short"]
    assert auth.setup_check(_bars(rising[:10]))["long"] == "too few bars"


def test_shadow_mode_never_opens() -> None:
    a = _acct()
    steer: dict[str, PerpSide] = {}
    call = {"market": "ETH", "action": "open", "side": "long"}
    ai.apply(a, _answer(call), _qs(a), M, T0, T0, "shadow", "m", steer, OK)
    assert steer == {}


def test_steer_overrides_the_rule_until_its_trade_ends_or_the_rule_agrees() -> None:
    a = _acct()
    meta: dict[str, Any] = {"ai_steer": {"ETH": {"side": "short", "opened": False}}}
    targets: dict[str, PerpSide | None] = {"SOL": PerpSide.LONG, "ETH": PerpSide.LONG}
    assert auth.apply_steer(a, meta, targets, T0) == {"ETH"}
    assert targets["ETH"] == PerpSide.SHORT
    # The open went through: the steer is marked opened.
    assert a.open("ETH", PerpSide.SHORT, M, T0).approved
    auth.after_orders(a, meta, T0)
    assert meta["ai_steer"]["ETH"]["opened"] is True
    # Its stop closes it: the steer ends and the rule is back in charge.
    a.close("ETH", M, T0, reason="STOP_LOSS")
    targets = {"SOL": PerpSide.LONG, "ETH": PerpSide.LONG}
    assert auth.apply_steer(a, meta, targets, T0) == set()
    assert targets["ETH"] == PerpSide.LONG and "ai_steer" not in meta
    assert a.events[-1]["event"] == "AI_STEER_ENDED" and a.events[-1]["why"] == "the trade ended"
    # The rule coming round to the steered side ends it too.
    meta = {"ai_steer": {"ETH": {"side": "long", "opened": False}}}
    assert auth.apply_steer(a, meta, {"ETH": PerpSide.LONG}, T0) == set()


def test_a_refused_open_drops_the_steer() -> None:
    a = _acct()
    meta: dict[str, Any] = {"ai_steer": {"ETH": {"side": "short", "opened": False}}}
    auth.after_orders(a, meta, T0)
    assert "ai_steer" not in meta and a.events[-1]["why"] == "open refused"
    assert "ETH" in a.stopped_today


def test_steer_is_ignored_without_full_authority() -> None:
    a = _acct(full=False)
    meta: dict[str, Any] = {"ai_steer": {"ETH": {"side": "short", "opened": False}}}
    targets: dict[str, PerpSide | None] = {"ETH": PerpSide.LONG}
    assert auth.apply_steer(a, meta, targets, T0) == set()
    assert targets["ETH"] == PerpSide.LONG and "ai_steer" not in meta


def _shadow(tmp: Path, equity: str) -> None:
    (tmp / "perps-main-rules.json").write_text(json.dumps({"meta": {"equity_usd": equity}}))


def test_guard_pulls_authority_back_when_it_trails_its_copy(tmp_path: Path) -> None:
    a = _acct()
    meta: dict[str, Any] = {"equity_usd": "9000"}
    auth.guard(a, meta, "main", tmp_path, T0)  # no copy yet: nothing happens
    assert "own_start" not in meta.get("ai_authority", {})
    _shadow(tmp_path, "10000")
    auth.guard(a, meta, "main", tmp_path, T0)
    assert meta["ai_authority"]["own_start"] == "9000"
    meta["equity_usd"] = "8600"  # -4.4% vs the copy's 0%: still within 5 points
    auth.guard(a, meta, "main", tmp_path, T0)
    assert a.params.ai_authority == "full"
    _shadow(tmp_path, "10200")  # copy +2%, account -4.4%: 6.4 points behind
    auth.guard(a, meta, "main", tmp_path, T0)
    assert a.params.ai_authority is None and meta["ai_authority"]["revoked"] is True
    assert a.events[-1]["event"] == "AI_AUTHORITY_REVOKED"
    # A restart with the full config stays pulled back for the rest of the run.
    b = _acct()
    auth.guard(b, meta, "main", tmp_path, T0)
    assert b.params.ai_authority is None


def test_guard_leaves_accounts_without_a_copy_alone(tmp_path: Path) -> None:
    a = _acct()
    meta: dict[str, Any] = {"equity_usd": "9000"}
    _shadow(tmp_path, "not a number")
    auth.guard(a, meta, "main", tmp_path, T0)
    auth.guard(a, meta, "spot-perps", tmp_path, T0)
    assert a.params.ai_authority == "full"


def test_the_rules_only_copies_load_without_any_ai(monkeypatch: Any) -> None:
    from trader.cli.perps import RULES_ONLY, _params_or_exit

    monkeypatch.setenv("TRADER_CONFIGS_DIR", str(Path(__file__).parents[2] / "configs"))
    for name in RULES_ONLY:
        p = _params_or_exit(name)
        assert p.ai_decisions is None and p.ai_authority is None
    from trader.cli.perps import ACCOUNTS

    # Reason: every account the guard grades has a rules-only copy that loads without AI.
    assert set(auth.SHADOWS.values()) == {ACCOUNTS[n][1] for n in RULES_ONLY}
