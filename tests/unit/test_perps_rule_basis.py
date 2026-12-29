"""The AI is told which averages chose the rule's side (ADR-101). TEST FIXTURES only."""

from __future__ import annotations

from decimal import Decimal as D

from tests.perps_support import T0, fixture_params
from trader.domain.enums import TrendState
from trader.perps import ai_decisions as ai
from trader.perps import ai_panel, rule_basis
from trader.perps.math import PerpSide
from trader.perps.simulator import PaperPerpsAccount
from trader.regimes.trend import is_ranging, trend_from_closes

UP = [D(100 + i) for i in range(260)]
# Reason: 200 bars of chop around a slow rise, then a dip: 50 over 200, but 10 under 30.
CHOP = [D(100) + D(i) / 50 + (D(5) if i % 2 else D(-5)) for i in range(240)]
CHOP += [D(102) + (D(3) if i % 2 else D(-3)) for i in range(20)]


def test_a_trending_market_names_the_50_200_pair() -> None:
    got = rule_basis.facts(UP)
    assert got is not None
    assert (got["market_is"], got["averages_used"], got["side"]) == ("trending", "50/200", "long")
    assert got["sma50"] == float(sum(UP[-50:]) / 50)


def test_a_ranging_market_names_the_10_30_pair_that_chose_the_side() -> None:
    assert is_ranging(CHOP)
    got = rule_basis.facts(CHOP)
    assert got is not None
    assert (got["market_is"], got["averages_used"], got["side"]) == ("ranging", "10/30", "short")
    assert got["sma10"] < got["sma30"]
    assert sum(CHOP[-50:]) / 50 > sum(CHOP[-200:]) / 200  # the pair the AI used to see says long
    assert trend_from_closes(CHOP) == TrendState.TRENDING_DOWN


def test_too_little_history_or_equal_averages_name_no_side() -> None:
    assert rule_basis.facts(UP[:199]) is None
    assert rule_basis.price_vs(D(100), UP[:49]) == {}
    flat = rule_basis.facts([D(100)] * 200)
    assert flat is not None and flat["side"] is None


def test_the_sign_says_whether_the_price_is_above_the_average() -> None:
    closes = [D(100)] * 200
    assert rule_basis.price_vs(D(103), closes) == {
        "price_vs_sma50_pct": 3.0,
        "price_vs_sma200_pct": 3.0,
    }
    assert rule_basis.price_vs(D("98.5"), closes)["price_vs_sma50_pct"] == -1.5


def test_every_question_carries_the_rule_and_both_prompts_explain_it() -> None:
    a = PaperPerpsAccount.start(fixture_params(), T0)
    qs = [ai.Question("SOL", "entry", PerpSide.SHORT)]
    px = {"SOL": D(110)}
    for closes, want in ((CHOP, "10/30"), (UP, "50/200")):
        item = ai.payload(a, qs, px, {"SOL": []}, {"SOL": closes}, 24, "4h", T0)["questions"][0]
        assert item["rule"]["averages_used"] == want
        assert (item["price_vs_sma50_pct"] > 0) is (px["SOL"] > sum(closes[-50:]) / 50)
    short = ai.payload(a, qs, px, {"SOL": []}, {}, 24, "4h", T0)["questions"][0]
    assert short["rule"] is None and "price_vs_sma50_pct" not in short
    for prompt in (ai.SYSTEM, ai_panel.CHALLENGER, ai_panel.ORCHESTRATOR):
        assert rule_basis.PROMPT in prompt


def test_a_held_trade_against_the_rule_keeps_its_own_side() -> None:
    """A breakout trade (ADR-077) stays the bot's; the fact only reports the rule's side."""
    a = PaperPerpsAccount.start(fixture_params(), T0)
    px = {"SOL": D(110), "ETH": D(2000)}
    assert a.open("SOL", PerpSide.SHORT, px, T0).approved
    qs = [ai.Question("SOL", "position", PerpSide.SHORT)]
    item = ai.payload(a, qs, px, {"SOL": []}, {"SOL": UP}, 24, "4h", T0)["questions"][0]
    assert item["side"] == "short" and item["rule"]["side"] == "long"
    assert "open\nposition that is not flipping" in rule_basis.PROMPT
