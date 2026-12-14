"""Journal prices keep significant digits, not cents (ADR-065). Values are TEST FIXTURES."""

from __future__ import annotations

from decimal import Decimal as D

import pytest

from tests.perps_support import T0, fixture_params
from trader.perps.math import PerpSide, price_text
from trader.perps.simulator import PaperPerpsAccount


@pytest.mark.parametrize(
    ("price", "text"),
    [
        ("0.2847945266032337", "0.284795"),  # TRX: cents showed 0.28
        ("0.05477303946534927", "0.0547730"),  # DOGE: cents showed 0.05
        ("55328.0912", "55328.1"),
        ("0.0000123456789", "0.0000123457"),  # no scientific notation
        ("1234567.89", "1234568"),  # never finer than whole units on big prices
    ],
)
def test_price_text_keeps_six_significant_digits(price: str, text: str) -> None:
    assert price_text(D(price)) == text


def test_price_text_of_zero_and_parses_back() -> None:
    assert price_text(D(0)) == "0"
    assert abs(D(price_text(D("0.272784123"))) - D("0.272784123")) < D("0.000001")


def test_opened_event_journals_a_sub_dollar_liquidation_price_in_full() -> None:
    marks = {"SOL": D("0.27")}
    a = PaperPerpsAccount.start(fixture_params(), T0)
    assert a.open("SOL", PerpSide.SHORT, marks, T0).approved
    opened = next(e for e in a.events if e["event"] == "OPENED")
    liq = D(opened["liquidation_price"])
    # Reason: a cent-rounded value would be 0.27 or 0.28 here, hiding the real distance.
    assert liq.as_tuple().exponent < -2
    entry = D(opened["entry"])
    distance_pct = (liq - entry) / entry * 100
    assert distance_pct >= fixture_params().min_liquidation_distance_pct
