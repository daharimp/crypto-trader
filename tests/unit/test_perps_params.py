"""Perps configuration fails closed (ADR-025, UD-23)."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path

import pytest
from pydantic import ValidationError

from tests.perps_support import fixture_file, fixture_params
from trader.perps.params import (
    RISK_KEYS,
    PerpsConfigFile,
    PerpsConfigUnresolvedError,
    load_perps_params,
    resolve,
)

ROOT = Path(__file__).resolve().parents[2]
TOP10 = ["BTC", "ETH", "BNB", "XRP", "SOL", "TRX", "HYPE", "ZEC", "DOGE", "LINK"]


def test_shipped_config_is_fully_approved() -> None:
    """UD-23 values (v2-v5), UD-26 assessed leverage (v7), UD-27 25x ceiling (v8), stop (v10)."""
    p = load_perps_params(ROOT / "configs")
    # v17: UD-46 BTC/ETH/SOL (ADR-080); v16: UD-45 chart TP1 (ADR-079); v15: UD-44 flip (ADR-077)
    assert p.version == 19
    assert p.ai_decisions == "act"
    assert p.stop_loss_pct_of_collateral == Decimal(30)  # UD-32, ADR-045
    assert (p.open_fee_bps, p.close_fee_bps, p.maintenance_bps) == (
        Decimal(7),
        Decimal(7),
        Decimal(20),
    )
    assert p.borrow_rate_pct_per_hour == Decimal("0.0016") and p.venue_max_leverage == Decimal(250)
    assert (p.max_leverage, p.target_leverage) == (Decimal(25), Decimal(25))
    assert p.max_collateral_per_position_pct == Decimal(8)  # UD-49: half of UD-41
    assert p.min_collateral_per_position_pct == Decimal(4)  # sized by setup score
    assert p.max_total_size_pct_of_equity == Decimal(2400)  # UD-41
    assert p.min_liquidation_distance_pct == Decimal("3.5") and p.max_open_positions == 6
    assert p.daily_loss_limit_pct == Decimal(50) and p.starting_collateral_usd == Decimal(10000)
    assert list(p.markets) == ["BTC", "ETH", "SOL"]  # UD-46: three coins (was six, UD-42)


def test_frozen_fixture_config_is_all_tbd() -> None:
    """Mechanism tests use the frozen all-TBD v1 copy, like the M1 fixtures (ADR-022)."""
    with pytest.raises(PerpsConfigUnresolvedError) as exc:
        load_perps_params(ROOT / "tests" / "fixtures" / "configs")
    for k in RISK_KEYS:
        assert f"risk.{k}" in exc.value.keys
    assert "starting_collateral_usd" in exc.value.keys


def test_fixture_resolves() -> None:
    p = fixture_params()
    assert p.max_leverage == Decimal(5) and p.max_open_positions == 3
    assert set(p.markets) == {"SOL", "ETH"}


def test_single_tbd_blocks_everything() -> None:
    f = fixture_file()
    f["risk"]["max_leverage"] = {"value": "TBD", "status": "unresolved", "ref": "UD-23"}
    with pytest.raises(PerpsConfigUnresolvedError) as exc:
        resolve(PerpsConfigFile.model_validate(f))
    assert exc.value.keys == ["risk.max_leverage"]


def test_missing_key_blocks() -> None:
    f = fixture_file()
    del f["risk"]["daily_loss_limit_pct"]
    with pytest.raises(PerpsConfigUnresolvedError):
        resolve(PerpsConfigFile.model_validate(f))


def test_live_mode_is_rejected() -> None:
    f = fixture_file()
    f["mode"] = "live"
    with pytest.raises(ValidationError):
        PerpsConfigFile.model_validate(f)


def test_approved_needs_approver() -> None:
    f = fixture_file()
    del f["risk"]["max_leverage"]["approved_by"]
    with pytest.raises(ValidationError):
        PerpsConfigFile.model_validate(f)


@pytest.mark.parametrize(
    "overrides", [{"max_leverage": "200"}, {"target_leverage": "6"}, {"target_leverage": "0.5"}]
)
def test_inconsistent_leverage_rejected(overrides: dict[str, str]) -> None:
    with pytest.raises(ValueError):
        fixture_params(**overrides)


def test_sizing_rounds_down_to_stay_under_cap() -> None:
    from trader.perps.math import PerpSide
    from trader.perps.risk import AccountView, check_open, size_open

    p = fixture_params()
    v = AccountView(
        Decimal("999.28"), Decimal("999.28"), Decimal(1000), frozenset(), Decimal(0), False
    )
    pr = size_open(p, v, "SOL", PerpSide.SHORT, Decimal(100))
    assert pr.collateral_usd == Decimal("199.85")
    assert check_open(p, v, pr).approved


def test_shipped_opening_leverage_is_assessed_and_clears_the_liquidation_rule() -> None:
    """UD-26/UD-27: up to 25x in a very calm market, lower in a jumpier one, 3.5% clear."""
    from trader.perps.math import PerpSide
    from trader.perps.risk import AccountView, check_open, size_open

    p = load_perps_params(ROOT / "configs")
    assert p.liquidation_buffer_daily_moves == Decimal(4)
    equity = p.starting_collateral_usd
    view = AccountView(equity, equity, equity, frozenset(), Decimal(0), False)
    seen = {}
    moves = {"very calm": "0.005", "calm": "0.010", "today's BTC": "0.020", "jumpy": "0.030"}
    for name, move in ((k, Decimal(v)) for k, v in moves.items()):
        for side in PerpSide:
            # Reason: the shipped bots size by setup score (ADR-054); the top score posts the
            # largest size, the hardest case for the liquidation rule.
            proposal = size_open(p, view, "SOL", side, Decimal(100), move, Decimal(1))
            decision = check_open(p, view, proposal)
            assert decision.approved, decision.reasons
            assert abs(proposal.liquidation_price - 100) >= p.min_liquidation_distance_pct
            seen[name] = proposal.leverage
    # Leverage is 1 / (4 x daily move + 0.27%), capped at the 25x ceiling.
    assert seen == {
        "very calm": Decimal(25),
        "calm": Decimal("23.4"),
        "today's BTC": Decimal(12),
        "jumpy": Decimal("8.1"),
    }
    # The total-size cap (2400% of equity, UD-41) still applies: at the top score one 25x
    # position posts 8% (UD-49) and is 200% of equity, so twelve fit exactly and more would not.
    big = size_open(p, view, "SOL", PerpSide.LONG, Decimal(100), Decimal("0.005"), Decimal(1))
    assert big.size_usd == equity * 2
    held = AccountView(
        equity - 5 * big.collateral_usd,
        equity,
        equity,
        frozenset({"SOL", "ETH", "XRP", "HYPE", "ZEC"}),
        12 * big.size_usd,
        False,
    )
    over = check_open(
        p,
        held,
        size_open(p, held, "BTC", PerpSide.LONG, Decimal(100), Decimal("0.005"), Decimal(1)),
    )
    assert not over.approved and "PERP_TOTAL_SIZE_ABOVE_CAP" in over.reasons
    # Unknown volatility: no position (fail closed).
    refused = check_open(p, view, size_open(p, view, "SOL", PerpSide.LONG, Decimal(100)))
    assert not refused.approved and refused.reasons == ["PERP_VOLATILITY_UNAVAILABLE"]


def test_buffer_is_optional_but_must_be_approved_and_positive() -> None:
    from tests.perps_support import fixture_file, fixture_params
    from trader.perps.params import PerpsConfigFile

    assert fixture_params().liquidation_buffer_daily_moves is None
    assert fixture_params(liquidation_buffer_daily_moves="4").liquidation_buffer_daily_moves == 4
    with pytest.raises(ValueError, match="must be positive"):
        fixture_params(liquidation_buffer_daily_moves="0")
    raw = fixture_file()
    raw["risk"]["liquidation_buffer_daily_moves"] = {
        "value": "TBD",
        "status": "unresolved",
        "ref": "UD-26",
    }
    with pytest.raises(PerpsConfigUnresolvedError) as exc:
        resolve(PerpsConfigFile.model_validate(raw))
    assert exc.value.keys == ["risk.liquidation_buffer_daily_moves"]


def test_a_config_without_a_stop_fails_closed() -> None:
    """Owner rule (ADR-042): every perps account assesses a stop-loss; none means exit 3."""
    with pytest.raises(PerpsConfigUnresolvedError) as exc:
        resolve(PerpsConfigFile.model_validate(fixture_file(stop_loss_pct_of_collateral="")))
    assert exc.value.keys == ["risk.stop_loss_pct_of_collateral"] and exc.value.refs == ["UD-31"]


@pytest.mark.parametrize(
    "name", sorted(p.name for p in (ROOT / "configs" / "perps").glob("*.yaml"))
)
def test_every_shipped_perps_account_has_an_approved_stop(name: str) -> None:
    p = load_perps_params(ROOT / "configs", name)
    assert p.stop_loss_pct_of_collateral is not None
    assert Decimal(0) < p.stop_loss_pct_of_collateral < Decimal(100)
