"""Saved state names every position's live stop, ladder or not (Dec 17 spot-perps check).

Values below are TEST FIXTURES with no market meaning.
"""

from __future__ import annotations

from decimal import Decimal as D

from tests.perps_support import T0, fixture_params, no_stop_params
from trader.perps.account_state import dump_account, load_account
from trader.perps.math import PerpSide
from trader.perps.simulator import PaperPerpsAccount

M = {"SOL": D(100), "ETH": D(2000)}


def _open(**overrides: str) -> PaperPerpsAccount:
    a = PaperPerpsAccount.start(fixture_params(**overrides), T0)
    assert a.open("SOL", PerpSide.SHORT, M, T0).approved
    return a


def test_no_ladder_account_saves_its_config_stop() -> None:
    a = _open(stop_loss_pct_of_collateral="6")
    p = dump_account(a)["positions"]["SOL"]
    # Reason: without a ladder the stop is never stored on the position itself.
    assert p["initial_stop"] is None
    assert p["stop_price"] == str(a.stop_price(a.positions["SOL"]))
    assert D(p["stop_price"]) > D(100)  # a short's stop sits above entry


def test_saved_stop_is_not_read_back() -> None:
    a = _open(stop_loss_pct_of_collateral="6")
    d = dump_account(a)
    d["positions"]["SOL"]["stop_price"] = "1"
    b = load_account(a.params, d)
    assert b.stop_price(b.positions["SOL"]) == a.stop_price(a.positions["SOL"])


def test_account_without_stop_saves_none() -> None:
    a = PaperPerpsAccount.start(no_stop_params(), T0)
    assert a.open("SOL", PerpSide.SHORT, M, T0).approved
    assert dump_account(a)["positions"]["SOL"]["stop_price"] is None
