"""Breakeven before TP1 and TP1 at a chart level (ADR-079, EXP-2026-033).

Values below are TEST FIXTURES with no market meaning, except where the shipped config files
are read on purpose.
"""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal as D

import pytest

from tests.conftest import SHIPPED_CONFIGS
from tests.perps_support import T0, fixture_params
from trader.perps.backtest import Bar
from trader.perps.chart_levels import chart_take_profit, swing_levels
from trader.perps.math import PerpSide
from trader.perps.params import load_perps_params
from trader.perps.session import _dump_account, _load_account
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
H4 = timedelta(hours=4)


def _account(side: PerpSide = PerpSide.SHORT, levels=None, **overrides: str) -> PaperPerpsAccount:  # type: ignore[no-untyped-def]
    a = PaperPerpsAccount.start(fixture_params(**{**LADDER, **overrides}), T0)
    if levels is not None:
        a.chart_levels["SOL"] = levels
    assert a.open("SOL", side, M, T0).approved
    return a


def _bar(a: PaperPerpsAccount, n: int, adverse: str, favorable: str, close: str) -> None:
    a.mark(
        {**M, "SOL": D(adverse)},
        T0 + n * H4,
        opens={"SOL": D(close)},
        favorable={"SOL": D(favorable)},
        closes={"SOL": D(close)},
    )


def _r(a: PaperPerpsAccount) -> D:
    p = a.positions["SOL"]
    assert p.initial_stop is not None
    return abs(p.entry_price - p.initial_stop)


# --- breakeven_at_r ----------------------------------------------------------------------
def test_stop_moves_to_entry_once_the_trade_is_far_enough_in_profit() -> None:
    a = _account(breakeven_at_r="1.5")
    p, r = a.positions["SOL"], _r(a)
    _bar(a, 1, str(p.entry_price), str(p.entry_price - D("1.5") * r), str(p.entry_price - r))
    assert p.moved_stop is not None and p.moved_stop < p.entry_price  # fees covered
    assert any(e["event"] == "STOP_TO_BREAKEVEN" for e in a.events)
    assert "SOL" in a.positions


def test_no_move_before_the_trigger() -> None:
    a = _account(breakeven_at_r="1.5")
    p, r = a.positions["SOL"], _r(a)
    _bar(a, 1, str(p.entry_price), str(p.entry_price - D("1.4") * r), str(p.entry_price))
    assert p.moved_stop is None


def test_bar_that_reaches_the_trigger_and_closes_past_entry_exits() -> None:
    a = _account(breakeven_at_r="1.5")
    p, r = a.positions["SOL"], _r(a)
    _bar(a, 1, str(p.entry_price), str(p.entry_price - 2 * r + D("0.01")), str(p.entry_price + 1))
    assert "SOL" not in a.positions
    assert a.events[-1]["reason"] == "STOP_LOSS"


def test_breakeven_never_loosens_a_tighter_stop() -> None:
    a = _account(breakeven_at_r="1.5")
    p, r = a.positions["SOL"], _r(a)
    tight = p.entry_price - r  # e.g. the AI already locked 1R
    p.moved_stop = tight
    _bar(a, 1, str(tight - 1), str(p.entry_price - D("1.6") * r), str(tight - 1))
    assert p.moved_stop == tight


def test_breakeven_must_come_before_tp1() -> None:
    with pytest.raises(ValueError, match="below take_profit_1_r"):
        fixture_params(**{**LADDER, "breakeven_at_r": "2"})


# --- take_profit_1_chart_max_r -----------------------------------------------------------
def test_tp1_sits_just_in_front_of_the_nearest_support_for_a_short() -> None:
    probe = _account()
    r, entry = _r(probe), probe.positions["SOL"].entry_price
    support = entry - D("1.5") * r
    a = _account(levels=([], [entry - D("0.5") * r, support]), take_profit_1_chart_max_r="2.1")
    p = a.positions["SOL"]
    assert p.chart_tp1 == entry - D("1.4") * r
    assert a.tp_price(p, 0) == p.chart_tp1
    assert a.tp_price(p, 1) == entry - 4 * r  # TP2 unchanged


def test_tp1_stays_at_its_r_value_without_a_level_in_range() -> None:
    probe = _account()
    r, entry = _r(probe), probe.positions["SOL"].entry_price
    a = _account(levels=([], [entry - 3 * r]), take_profit_1_chart_max_r="2.1")
    p = a.positions["SOL"]
    assert p.chart_tp1 is None and a.tp_price(p, 0) == entry - 2 * r


def test_chart_tp1_fills_and_moves_the_stop_and_survives_a_restart() -> None:
    probe = _account()
    r, entry = _r(probe), probe.positions["SOL"].entry_price
    a = _account(levels=([], [entry - D("1.5") * r]), take_profit_1_chart_max_r="2.1")
    a2 = _load_account(a.params, _dump_account(a))
    assert a2.positions["SOL"].chart_tp1 == a.positions["SOL"].chart_tp1
    _bar(a2, 1, str(entry), str(entry - D("1.45") * r), str(entry - D("1.2") * r))
    p = a2.positions["SOL"]
    assert p.tps_hit == 1 and p.moved_stop is not None and p.moved_stop < entry


def test_chart_tp1_needs_a_ladder_and_a_sane_range() -> None:
    with pytest.raises(ValueError, match="needs the take-profit ladder"):
        fixture_params(stop_loss_pct_of_collateral="30", take_profit_1_chart_max_r="2")
    with pytest.raises(ValueError, match="at least 1 and below"):
        fixture_params(**{**LADDER, "take_profit_1_chart_max_r": "4"})


def test_swing_levels_ignore_unconfirmed_pivots() -> None:
    lows = [D(x) for x in (10, 9, 8, 5, 8, 9, 10, 9, 8, 7)]
    bars = [Bar(T0 + i * H4, lo + 1, lo + 2, lo, lo + 1) for i, lo in enumerate(lows)]
    highs, found = swing_levels(bars, T0 + len(bars) * H4)
    assert D(5) in found  # confirmed 3 bars later
    assert D(7) not in found  # the latest bar is not confirmed yet
    assert swing_levels(bars, T0 + 6 * H4)[1] == []  # before the third bar after it closed
    assert isinstance(highs, list)


def test_chart_take_profit_for_a_long_uses_resistance() -> None:
    tp = chart_take_profit(PerpSide.LONG, D(100), D(90), ([D(105), D(115), D(130)], []), D(2))
    assert tp == D(114)
    assert chart_take_profit(PerpSide.LONG, D(100), D(100), ([D(115)], []), D(2)) is None


# --- shipped configs (owner card, 2026-12-17, UD-45) -------------------------------------
def test_shipped_configs_follow_the_owner_pick() -> None:
    main = load_perps_params(SHIPPED_CONFIGS, "jupiter.yaml")
    degen = load_perps_params(SHIPPED_CONFIGS, "jupiter-degen.yaml")
    spot = load_perps_params(SHIPPED_CONFIGS, "jupiter-spot-perps.yaml")
    assert main.take_profit_1_chart_max_r == D("2.1") and main.breakeven_at_r is None
    assert degen.breakeven_at_r == D("1.5") and degen.take_profit_1_chart_max_r is None
    assert spot.breakeven_at_r is None and spot.take_profit_1_chart_max_r is None
    for twin in ("main-500.yaml", "degen-500.yaml", "spot-perps-500.yaml"):
        p = load_perps_params(SHIPPED_CONFIGS, twin)
        assert p.breakeven_at_r is None and p.take_profit_1_chart_max_r is None
