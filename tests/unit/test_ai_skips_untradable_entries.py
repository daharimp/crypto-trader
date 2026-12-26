"""The AI is not asked about a coin the account is too small to open (ADR-095)."""

from __future__ import annotations

from dataclasses import replace
from decimal import Decimal as D

import pytest

from tests.conftest import SHIPPED_CONFIGS
from tests.perps_support import T0
from trader.perps import ai_decisions as ai
from trader.perps.math import PerpSide
from trader.perps.params import PerpsParams, load_perps_params
from trader.perps.risk import AccountView, contract_fits, size_open
from trader.perps.simulator import PaperPerpsAccount

MARKS = {"BTC": D("49850"), "ETH": D("1587"), "SOL": D("61")}
LONG, SHORT = PerpSide.LONG, PerpSide.SHORT


def _twin(equity: str) -> PerpsParams:
    params = load_perps_params(SHIPPED_CONFIGS, "degen-500.yaml")
    return replace(params, starting_collateral_usd=D(equity))


def _acct(equity: str) -> PaperPerpsAccount:
    a = PaperPerpsAccount.start(_twin(equity), T0)
    a.daily_moves = dict.fromkeys(MARKS, D("0.03"))
    a.confidence = dict.fromkeys(MARKS, D(1))
    return a


def _asked(
    a: PaperPerpsAccount, targets: dict[str, PerpSide | None], full: bool = False
) -> list[tuple[str, str]]:
    qs = ai.questions(a, targets, MARKS, D(1), T0, act_from_r=D(1), full=full)
    return [(q.market, q.kind) for q in qs]


def test_an_entry_too_small_for_one_contract_is_not_asked_about() -> None:
    # Reason: half an ETH at $1,587 needs $79.35 at 10x; 24% of $228 is $54.72.
    a = _acct("228")
    assert _asked(a, {"BTC": None, "ETH": LONG, "SOL": None}) == []
    assert _asked(a, {"BTC": SHORT, "ETH": LONG, "SOL": None}) == [("BTC", "entry")]
    # The rule still tries it, and the refusal stays in the journal.
    a.apply_signal("ETH", LONG, MARKS, T0, T0)
    assert a.events[-1]["reasons"] == ["PERP_BELOW_ONE_CONTRACT"]


def test_an_entry_that_fits_is_still_asked_about() -> None:
    a = _acct("500")
    assert _asked(a, {"BTC": None, "ETH": LONG, "SOL": None}) == [("ETH", "entry")]


def test_a_full_authority_account_is_not_offered_the_coin_as_flat_either() -> None:
    asked = _asked(_acct("228"), {"BTC": None, "ETH": None, "SOL": None}, full=True)
    assert asked == [("BTC", "flat"), ("SOL", "flat")]


def test_an_open_position_is_always_asked_about_even_when_it_would_no_longer_fit() -> None:
    a = _acct("500")
    assert a.open("ETH", LONG, MARKS, T0).approved
    a.cash_usd -= D(300)
    assert not contract_fits(a.params, a.equity(MARKS), "ETH", MARKS["ETH"])
    # A flip closes the position, so both questions stay.
    kinds = _asked(a, {"BTC": None, "ETH": SHORT, "SOL": None})
    assert kinds == [("ETH", "position"), ("ETH", "entry")]


def test_a_doubtful_trade_one_cent_short_counts_as_fitting() -> None:
    params = _twin("500")  # half an ETH needs $79.35, which is 24% of $330.625
    assert contract_fits(params, D("330.6245"), "ETH", MARKS["ETH"])
    assert not contract_fits(params, D("330.50"), "ETH", MARKS["ETH"])


def test_an_account_without_contract_sizes_always_fits() -> None:
    params = replace(_twin("1"), contract_sizes=None)
    assert contract_fits(params, D(1), "ETH", MARKS["ETH"])


@pytest.mark.parametrize("market", list(MARKS))
def test_a_no_never_hides_a_trade_the_risk_code_would_open(market: str) -> None:
    params, seen = _twin("500"), set()
    for cents in range(10_000, 40_000, 37):
        equity = D(cents) / 100
        view = AccountView(equity, equity, equity, frozenset(), D(0), False)
        fits = contract_fits(params, equity, market, MARKS[market])
        seen.add(fits)
        if fits:
            continue
        for move in ("0.01", "0.03", "0.08"):
            for score in ("0", "0.5", "1"):
                p = size_open(params, view, market, LONG, MARKS[market], D(move), D(score))
                assert p.size_usd == 0
    assert seen == {True, False}
