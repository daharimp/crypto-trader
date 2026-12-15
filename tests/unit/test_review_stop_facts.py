"""Per-trade review facts carry the stop each trade opened with (ADR-068). TEST FIXTURES."""

from __future__ import annotations

from decimal import Decimal as D
from typing import Any

import pytest

from tests.perps_support import T0, fixture_params, no_stop_params
from tests.unit.test_perps_ladder import LADDER
from trader.assistant.trade_review import STOP_NOTE, stop_facts
from trader.perps.math import PerpSide
from trader.perps.simulator import PaperPerpsAccount
from trader.perps.trade_log import perps_trades

MARKS = {"SOL": D("0.27")}
SETTINGS = {"risk": {"stop_loss_pct_of_collateral": {"value": 30}}}


def _opened(a: PaperPerpsAccount) -> dict[str, Any]:
    return next(e for e in a.events if e["event"] == "OPENED")


def test_opened_journals_the_ladder_stop_it_opens_with() -> None:
    a = PaperPerpsAccount.start(fixture_params(**LADDER), T0)
    assert a.open("SOL", PerpSide.SHORT, MARKS, T0).approved
    pos = a.positions["SOL"]
    assert pos.initial_stop is not None
    stop = D(_opened(a)["stop_price"])
    assert abs(stop - pos.initial_stop) < D("0.000001")
    assert stop > pos.entry_price  # a short's stop sits above the entry


def test_opened_journals_the_computed_stop_without_a_ladder() -> None:
    a = PaperPerpsAccount.start(fixture_params(), T0)
    assert a.open("SOL", PerpSide.LONG, MARKS, T0).approved
    pos = a.positions["SOL"]
    assert pos.initial_stop is None
    expected = a.stop_price(pos)
    assert expected is not None
    assert abs(D(_opened(a)["stop_price"]) - expected) < D("0.000001")


def test_opened_has_no_stop_field_when_none_is_configured() -> None:
    a = PaperPerpsAccount.start(no_stop_params(), T0)
    assert a.open("SOL", PerpSide.LONG, MARKS, T0).approved
    assert "stop_price" not in _opened(a)


def test_trade_and_facts_use_the_journaled_stop() -> None:
    a = PaperPerpsAccount.start(fixture_params(**LADDER), T0)
    assert a.open("SOL", PerpSide.SHORT, MARKS, T0).approved
    a.close("SOL", MARKS, T0, reason="MANUAL")
    (trade,) = perps_trades(a.events, "degen")
    assert trade["stop_at_entry"] == float(_opened(a)["stop_price"])
    sf = stop_facts(trade, SETTINGS)
    assert sf is not None
    assert sf["source"].startswith("journaled") and sf["note"] == STOP_NOTE
    assert sf["distance_pct"] == round(abs(sf["price"] / trade["entry"] - 1) * 100, 2)


@pytest.mark.parametrize(("side", "above"), [("short", True), ("long", False)])
def test_older_trades_get_a_stop_estimated_from_the_setting(side: str, above: bool) -> None:
    # Reason: TRX short of 2026-12-13 on main: $75 collateral, $1,226 size, 30% stop.
    trade = {
        "account": "main",
        "side": side,
        "entry": 0.268991,
        "size_usd": 1226.0,
        "collateral_usd": 75.0,
        "stop_at_entry": None,
    }
    sf = stop_facts(trade, SETTINGS)
    assert sf is not None and sf["source"].startswith("estimated")
    assert (sf["price"] > trade["entry"]) is above
    assert sf["distance_pct"] == pytest.approx(75 * 0.30 / 1226 * 100, abs=0.01)


def test_spot_trades_and_unreadable_settings() -> None:
    assert stop_facts({"account": "spot", "entry": 1.0}, SETTINGS) is None
    bad = {"account": "main", "side": "long", "entry": 1.0, "size_usd": 0, "collateral_usd": 1}
    sf = stop_facts(bad, {"risk": {}})
    assert sf is not None and sf["price"] is None and sf["source"] == "unknown"
