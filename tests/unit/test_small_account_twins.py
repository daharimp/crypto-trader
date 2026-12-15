"""The $500 small-account paper twins (ADR-075, UD-43): whole contracts and score sizing."""

from __future__ import annotations

from dataclasses import replace
from decimal import Decimal as D

import pytest
import yaml

import trader.cli.perps as perps_cli
from tests.conftest import SHIPPED_CONFIGS
from trader.meme.moonbot import Moonbot
from trader.meme.params import load_moonbot_params
from trader.perps.math import PerpSide
from trader.perps.params import PerpsParams, load_perps_file, load_perps_params
from trader.perps.review_facts import ACCOUNTS as REVIEW_ACCOUNTS
from trader.perps.risk import AccountView, check_open, size_open

TWINS = {
    "main-500": "jupiter.yaml",
    "degen-500": "jupiter-degen.yaml",
    "spot-perps-500": "jupiter-spot-perps.yaml",
}
# The only risk settings a twin may set differently from the $10k account it copies.
TWIN_CHANGES = {
    "max_collateral_per_position_pct",
    "min_collateral_per_position_pct",
    "max_leverage",
    "target_leverage",
    "max_total_size_pct_of_equity",
}


def _view(equity: str = "500", cash: str | None = None) -> AccountView:
    return AccountView(
        free_cash_usd=D(cash or equity),
        equity_usd=D(equity),
        day_start_equity_usd=D(equity),
        open_markets=frozenset(),
        gross_size_usd=D(0),
        halted=False,
    )


def _main_twin(**changes: object) -> PerpsParams:
    return replace(load_perps_params(SHIPPED_CONFIGS, "main-500.yaml"), **changes)  # type: ignore[arg-type]


# -- the shipped twin files ------------------------------------------------------------------


@pytest.mark.parametrize("twin,source", TWINS.items())
def test_each_twin_copies_its_bot_except_size_leverage_coins_and_balance(
    twin: str, source: str
) -> None:
    t = load_perps_file(SHIPPED_CONFIGS, f"{twin}.yaml")
    s = load_perps_file(SHIPPED_CONFIGS, source)
    assert t.starting_collateral_usd.value == D(500)
    assert t.costs == s.costs and t.venue_limits == s.venue_limits
    assert t.ai_decisions == s.ai_decisions
    assert set(t.risk) == set(s.risk)
    for key in set(t.risk) - TWIN_CHANGES:
        assert t.risk[key] == s.risk[key], key
    assert [m.market for m in t.markets] == ["BTC", "ETH", "SOL", "XRP", "DOGE", "LINK"]
    p = load_perps_params(SHIPPED_CONFIGS, f"{twin}.yaml")
    assert (p.min_collateral_per_position_pct, p.max_collateral_per_position_pct) == (6, 24)
    assert p.stop_loss_pct_of_collateral is not None  # every trade keeps a stop


def test_leveraged_twins_cap_at_the_us_venue_10x_and_trade_whole_contracts() -> None:
    for twin in ("main-500", "degen-500"):
        p = load_perps_params(SHIPPED_CONFIGS, f"{twin}.yaml")
        assert p.max_leverage == p.target_leverage == 10
        assert p.contract_sizes == {
            "BTC": D("0.01"),
            "ETH": D("0.5"),
            "SOL": D(5),
            "XRP": D(500),
            "DOGE": D(5000),
            "LINK": D(50),
        }
    # Reason: at 1x a $500 account cannot hold one contract, so spot-perps sizes in fractions.
    assert load_perps_params(SHIPPED_CONFIGS, "spot-perps-500.yaml").contract_sizes is None


def test_twins_are_registered_everywhere_a_perps_account_is() -> None:
    for twin in TWINS:
        assert perps_cli.ACCOUNTS[twin][0] == REVIEW_ACCOUNTS[twin][0] == f"{twin}.yaml"
        assert twin in perps_cli.PACING and twin not in perps_cli.RETIRED
    assert perps_cli.resolve_signal("spot-perps-500", None) == perps_cli.FIXED_SIGNALS["spot-perps"]
    compose = yaml.safe_load((SHIPPED_CONFIGS.parent / "docker-compose.yml").read_text())
    for svc in ("perps-main-500", "perps-degen-500", "perps-spot-perps-500", "moonbot-500"):
        assert svc in compose["services"]


# -- whole contracts -------------------------------------------------------------------------


def test_a_position_rounds_to_the_nearest_whole_contract() -> None:
    p = _main_twin(liquidation_buffer_daily_moves=None, target_leverage=D(6))
    # 24% of $500 = $120 at 6x = $720 of BTC at $45,000: 1.6 contracts of $450 -> 2.
    pr = size_open(p, _view(), "BTC", PerpSide.SHORT, D(45000), None, D(1))
    assert pr.size_usd == D(900) and pr.collateral_usd == D(120)
    assert pr.leverage == D("7.5")
    assert check_open(p, _view(), pr).approved


def test_one_contract_raises_collateral_but_never_past_10x_or_the_cap() -> None:
    p = _main_twin(liquidation_buffer_daily_moves=None, target_leverage=D(4))
    # Weakest setup: 6% = $30 at 4x = $120, below one ETH contract (0.5 x $1,400 = $700).
    pr = size_open(p, _view(), "ETH", PerpSide.LONG, D(1400), None, D(0))
    assert pr.size_usd == D(700) and pr.collateral_usd == D(70)  # 10x, inside the 24% cap
    decision = check_open(p, _view(), pr)
    assert decision.approved
    assert pr.size_usd / pr.collateral_usd <= p.max_leverage


def test_a_trade_that_cannot_carry_one_contract_is_refused() -> None:
    p = _main_twin(liquidation_buffer_daily_moves=None, target_leverage=D(4))
    # One BTC contract at $150,000 is $1,500: 10x needs $150, above 24% of $500 ($120).
    pr = size_open(p, _view(), "BTC", PerpSide.LONG, D(150000), None, D(1))
    decision = check_open(p, _view(), pr)
    assert not decision.approved
    assert decision.reasons == ["PERP_BELOW_ONE_CONTRACT"]


def test_free_cash_limits_the_contracts_too() -> None:
    p = _main_twin(liquidation_buffer_daily_moves=None, target_leverage=D(4))
    pr = size_open(p, _view(cash="40"), "SOL", PerpSide.LONG, D(100), None, D(1))
    # $40 free: 4x = $160 -> nearest is one $500 contract, which needs $50 at 10x: refused.
    assert not check_open(p, _view(cash="40"), pr).approved


def test_a_market_without_a_contract_size_sizes_in_fractions() -> None:
    p = load_perps_params(SHIPPED_CONFIGS, "spot-perps-500.yaml")
    pr = size_open(p, _view(), "BTC", PerpSide.LONG, D(45000), None, D(0.5))
    assert pr.collateral_usd == pr.size_usd == D(75)  # 15% of $500 at 1x


# -- Moonbot twin ----------------------------------------------------------------------------


def test_moonbot_twin_copies_moonbot_filters_signals_and_exits() -> None:
    twin = load_moonbot_params(SHIPPED_CONFIGS / "meme" / "moonbot-500.yaml")
    main = load_moonbot_params(SHIPPED_CONFIGS / "meme" / "moonbot.yaml")
    assert twin.filters == main.filters and twin.signals == main.signals
    same = twin.model_dump(exclude={"version", "starting_balance_usd", "position_pct_of_equity"})
    other = main.model_dump(exclude={"version", "starting_balance_usd", "position_pct_of_equity"})
    other["min_position_pct_of_equity"] = D(6)
    assert same == other
    assert twin.starting_balance_usd == 500
    assert (twin.min_position_pct_of_equity, twin.position_pct_of_equity) == (6, 24)


def test_moonbot_size_follows_the_entry_score_inside_the_range() -> None:
    twin = Moonbot(load_moonbot_params(SHIPPED_CONFIGS / "meme" / "moonbot-500.yaml"))
    s = twin.p.signals
    top = sum(s.points.values())
    assert twin.size_pct(s.min_score) == pytest.approx(6)
    assert twin.size_pct(top) == pytest.approx(24)
    assert twin.size_pct((s.min_score + top) / 2) == pytest.approx(15)
    assert twin.size_pct(None) == pytest.approx(6)  # no score never buys more than the minimum
    flat = Moonbot(load_moonbot_params(SHIPPED_CONFIGS / "meme" / "moonbot.yaml"))
    assert flat.size_pct(top) == flat.size_pct(s.min_score) == pytest.approx(10)


def test_moonbot_refuses_a_misspelled_risk_key(tmp_path: object) -> None:
    from pathlib import Path

    raw = yaml.safe_load((SHIPPED_CONFIGS / "meme" / "moonbot-500.yaml").read_text())
    raw["risk"]["min_position_pct_of_equty"] = raw["risk"].pop("min_position_pct_of_equity")
    path = Path(str(tmp_path)) / "moonbot.yaml"
    path.write_text(yaml.safe_dump(raw))
    with pytest.raises(ValueError, match="unknown Moonbot risk settings"):
        load_moonbot_params(path)
