"""AI entry skips may not argue with the trend rule's direction (ADR-079). Values are TEST
FIXTURES with no market meaning."""

from __future__ import annotations

from decimal import Decimal as D
from typing import Any

from tests.perps_support import T0
from tests.unit.test_perps_ai_decisions import M, _acct, _answer
from trader.perps import ai_decisions as ai
from trader.perps import ai_panel, entry_review
from trader.perps.math import PerpSide


def _skip(side: PerpSide, **call: Any) -> tuple[set[str], dict[str, Any]]:
    """Ask about an ETH entry on ``side``, answer ``call``; return skipped coins and the event."""
    a = _acct()
    qs = ai.questions(a, {"SOL": PerpSide.LONG, "ETH": side}, M, D(1), T0)
    skipped = ai.apply(a, _answer({"market": "ETH", "action": "skip", **call}), qs, M, T0, T0,
                       "act", "m")  # fmt: skip
    return skipped, a.events[-1]


def test_a_skip_about_entry_location_still_stands() -> None:
    skipped, e = _skip(PerpSide.SHORT, skip_basis="entry_location",
                       reason="chases a 6% drop in 3 bars into a bounce")  # fmt: skip
    assert skipped == {"ETH"}
    assert e["applied"] and e["refused"] is None and e["skip_basis"] == "entry_location"


def test_a_skip_on_trend_grounds_is_refused_and_the_rule_enters() -> None:
    skipped, e = _skip(PerpSide.LONG, skip_basis="trend", reason="weak tape")
    assert skipped == set()
    assert not e["applied"] and e["refused"] == entry_review.REFUSED


def test_a_long_skip_whose_reason_argues_with_the_direction_is_refused() -> None:
    skipped, e = _skip(PerpSide.LONG, skip_basis="event",
                       reason="Long below SMA200 63.8 in risk_off macro before PPI")  # fmt: skip
    assert skipped == set() and e["refused"] == entry_review.REFUSED


def test_words_that_support_a_short_do_not_refuse_its_skip() -> None:
    skipped, e = _skip(PerpSide.SHORT, reason="new short into PPI despite clean downtrend, "
                       "risk_off; thin book")  # fmt: skip
    assert skipped == {"ETH"} and e["refused"] is None


def test_skip_refusal_edges() -> None:
    assert entry_review.skip_refusal("long", None, "") is None
    assert entry_review.skip_refusal("short", "liquidity", "thin book") is None
    assert entry_review.skip_refusal("short", None, "counter-trend short into an uptrend")
    assert entry_review.skip_refusal("long", "trend", "") == entry_review.REFUSED


def test_a_skip_basis_outside_the_list_is_a_bad_answer() -> None:
    try:
        ai.AiCall.model_validate({"market": "ETH", "action": "skip", "skip_basis": "vibes"})
    except ValueError:
        return
    raise AssertionError("an unknown skip_basis must not validate")


def test_every_model_on_the_panel_is_told_the_rule_owns_the_direction() -> None:
    assert entry_review.PROMPT in ai.SYSTEM and entry_review.PROMPT in ai_panel.ORCHESTRATOR
    assert "against new longs" not in ai_panel.ORCHESTRATOR
    assert "rate that objection 3" in ai_panel.CHALLENGER
