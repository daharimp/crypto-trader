"""Follow-lane pricing: pool-bounded fills, rug exits and trusted quote pairs (Dec 17 fix)."""

from __future__ import annotations

from typing import Any

import pytest

from tests.unit.test_meme_follow import ROOT, _buy, _lane, _price, _run, _sell, _t
from trader.meme.sources import TRUSTED_QUOTES, parse_pairs
from trader.meme.walletwatch import WSOL, WatchState, load_watch_settings

TOKEN = "Coin1111111111111111111111111111111111111111"
JUNK = "Junk1111111111111111111111111111111111111111"


def test_a_round_trip_in_a_deep_pool_costs_about_the_fees() -> None:
    lane = _lane()
    _run(lane, [_buy(0), _price(3, 1.0, liq=10_000_000.0)])
    rows = _run(lane, [_price(1810, 1.0, liq=10_000_000.0)])  # time stop at the same price
    # 1% swap fee each way, $0.05 network fee each way, almost no impact in a $10M pool.
    assert rows[0]["reason"] == "time_stop"
    assert rows[0]["pnl_usd"] == pytest.approx(-10.2, abs=0.5)


def test_buying_costs_the_constant_product_price() -> None:
    lane = _lane()
    rows = _run(lane, [_buy(0), _price(3, 1.0, liq=20_000.0)])
    # $500 into a pool with $10k on its quote side: average price 1 + 500/10k, plus the fee.
    assert rows[0]["entry_price"] == pytest.approx((1.0 + 2 * 500 / 20_000) * 1.01)


def test_a_sale_never_fetches_more_than_the_pool_holds() -> None:
    lane = _lane()
    _run(lane, [_buy(0), _price(3, 1.0, liq=40_000.0)])
    # Price up 10,000x but the pool holds only $5,000: the sale cannot fetch more than the
    # pool's quote side ($2,500), whatever the paper value of the tokens. The jump is held
    # on its first quote and acted on when the next quote confirms it.
    assert _run(lane, [_price(20, 10_000.0, liq=5_000.0)])[0]["type"] == "PRICE_HELD"
    rows = _run(lane, [_price(40, 10_000.0, liq=5_000.0)])
    assert [r["step"] for r in rows if r["type"] == "TAKE_PROFIT"] == [1, 2, 3]
    assert rows[-1]["reason"] == "ladder_done" and 0 < rows[-1]["pnl_usd"] < 2_500


def test_a_rug_is_priced_no_higher_than_before_the_collapse() -> None:
    # The Dec 17 case: a 0.000039 coin, then its real pool emptied and the deepest pair left
    # (quoted in a junk token) said 0.4937. The rug must not book that as a 13,000x win.
    lane = _lane()
    _run(lane, [_buy(0), _price(3, 3.775e-05, liq=38_349.75)])
    _run(lane, [_price(30, 3.9e-05, liq=38_000.0)])
    rows = _run(lane, [_price(60, 0.4937, liq=1_000.0)])
    assert rows[0]["type"] == "PRICE_HELD"  # the 12,700x quote is held, the rug is not
    assert rows[-1]["reason"] == "rug"
    assert rows[-1]["price"] == pytest.approx(3.9e-05)
    assert rows[-1]["pnl_usd"] < 0


def test_a_real_rug_still_sells_at_the_collapsed_price() -> None:
    lane = _lane()
    _run(lane, [_buy(0), _price(3, 1.0, liq=40_000.0)])
    rows = _run(lane, [_price(20, 0.01, liq=500.0)])
    assert rows[0]["reason"] == "rug" and rows[0]["price"] == pytest.approx(0.01)
    assert rows[0]["pnl_usd"] < -490


def test_an_empty_pool_is_not_bought() -> None:
    lane = _lane()
    rows = _run(lane, [_buy(0), _price(3, 1.0, liq=0.0)])
    assert rows[0]["type"] == "SKIPPED" and rows[0]["reason"] == "no_liquidity"
    assert lane.positions == {}


def _pair(base: str, quote: str, pair: str, liq: float, price: str) -> dict[str, Any]:
    return {
        "pairAddress": pair,
        "dexId": "meteora",
        "baseToken": {"address": base},
        "quoteToken": {"address": quote},
        "priceUsd": price,
        "liquidity": {"usd": liq},
    }


def test_only_sol_and_stablecoin_pairs_price_the_watch() -> None:
    answer = [
        _pair(TOKEN, WSOL, "real", 900.0, "0.000039"),
        _pair(TOKEN, JUNK, "junk", 3_000.0, "0.4937"),  # deeper, but quoted in a junk token
    ]
    assert parse_pairs(answer)[TOKEN]["pair"] == "junk"  # the recorder's choice is unchanged
    got = parse_pairs(answer, TRUSTED_QUOTES)[TOKEN]
    assert got["pair"] == "real" and got["price_usd"] == pytest.approx(0.000039)
    assert got["quote_token"] == WSOL
    assert parse_pairs([_pair(TOKEN, JUNK, "junk", 3_000.0, "0.4937")], TRUSTED_QUOTES) == {}


def test_price_rows_name_their_pair() -> None:
    state = WatchState(load_watch_settings(ROOT / "configs" / "meme" / "watch.yaml"))
    pairs = parse_pairs([_pair(TOKEN, WSOL, "real", 900.0, "0.000039")], TRUSTED_QUOTES)
    rows = state.on_prices(pairs, "2026-12-17T08:00:00+00:00")
    assert rows[0]["pair"] == "real" and rows[0]["price_usd"] == pytest.approx(0.000039)


# -- bad single quotes (Dec 17 19:30 fake +$52,883) --------------------------------------------


def test_one_absurd_quote_does_not_fill_the_ladder() -> None:
    # The Dec 17 case: bought at about $0.0000129, then one quote said $433.95.
    lane = _lane()
    lane.min_liquidity_from = _t(60)  # bought before the pool floor existed (ADR-093)
    _run(lane, [_buy(0), _price(3, 1.245e-05, liq=15_669.73)])
    rows = _run(lane, [_price(20, 433.95, liq=200_000.0)])
    assert [r["type"] for r in rows] == ["PRICE_HELD"]
    assert rows[0]["last_price"] == pytest.approx(1.245e-05)
    assert lane.positions["M1"].step == 0
    # The next quote is back to normal: the bad one is dropped and nothing was sold.
    assert _run(lane, [_price(40, 1.3e-05, liq=15_700.0)]) == []
    assert lane.positions["M1"].tokens == lane.positions["M1"].tokens_at_open


def test_a_confirmed_jump_is_traded() -> None:
    lane = _lane()
    _run(lane, [_buy(0), _price(3, 1.0, liq=1_000_000.0)])
    assert _run(lane, [_price(20, 30.0, liq=1_000_000.0)])[0]["type"] == "PRICE_HELD"
    rows = _run(lane, [_price(40, 32.0, liq=1_000_000.0)])  # within 2x of the held price
    assert [r["step"] for r in rows if r["type"] == "TAKE_PROFIT"] == [1, 2, 3]
    assert rows[-1]["reason"] == "ladder_done" and rows[-1]["pnl_usd"] > 0


def test_a_moderate_move_is_not_held() -> None:
    lane = _lane()
    _run(lane, [_buy(0), _price(3, 1.0)])
    rows = _run(lane, [_price(20, 5.5)])  # 5.5x: under the 20x guard, acted on at once
    assert [r["step"] for r in rows if r["type"] == "TAKE_PROFIT"] == [1, 2, 3]


def test_a_held_quote_with_a_collapsed_pool_is_still_a_rug() -> None:
    lane = _lane()
    _run(lane, [_buy(0), _price(3, 1.0, liq=40_000.0)])
    rows = _run(lane, [_price(20, 500.0, liq=100.0)])
    assert [r["type"] for r in rows] == ["PRICE_HELD", "CLOSED"]
    assert rows[1]["reason"] == "rug" and rows[1]["price"] == pytest.approx(1.0)
    assert rows[1]["pnl_usd"] < 0


def test_a_wallet_sale_exits_while_quotes_are_held() -> None:
    lane = _lane()
    _run(lane, [_buy(0), _price(3, 1.0), _price(30, 1.4)])
    _run(lane, [_sell(40)])
    # Bad quotes more than 2x apart never confirm; the exit goes out at the last good price.
    rows = _run(lane, [_price(45, 100.0), _price(65, 900.0)])
    closed = [r for r in rows if r["type"] == "CLOSED"]
    assert closed[0]["reason"] == "wallet_sold" and closed[0]["price"] == pytest.approx(1.4)


def test_the_shipped_guard_is_20x() -> None:
    from trader.meme.follow import load_follow_params

    assert (
        load_follow_params(ROOT / "configs" / "meme" / "follow.yaml").filters.max_tick_jump_x
        == 20  # the code default; follow.yaml does not set it
    )
