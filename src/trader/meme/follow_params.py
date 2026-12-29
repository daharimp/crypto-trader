"""Settings of the wallet-follow lane (ADR-085): every risk and cost value must be approved."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, ConfigDict, Field


class FollowConfigUnresolvedError(ValueError):
    """A risk or cost value is still TBD: the lane must not run (exit 3)."""


class FollowFilters(BaseModel):
    """Which buys are followed and which wallets make the list. Strategy settings, not risk."""

    model_config = ConfigDict(extra="forbid")

    latency_s: float = Field(ge=0)
    max_fill_wait_s: float = Field(gt=0)
    min_follow_sol: float = Field(ge=0)
    max_pair_age_min: float = Field(gt=0)
    rug_liquidity_fraction: float = Field(gt=0, lt=1)
    drop_after_losses: int = Field(ge=1)
    list_min_closed: int = Field(ge=1)
    list_min_win_rate: float = Field(ge=0, le=1)
    list_active_days: int = Field(ge=1)
    list_max_wallets: int = Field(gt=0)
    # A buy seen more than this long after it landed on chain is not copied.
    max_signal_lag_s: float = Field(default=30, gt=0)
    # A price more than this many times the last one is held until the next price confirms
    # it (within 2x). A single bad quote cannot fill the take-profit ladder.
    max_tick_jump_x: float = Field(default=20, gt=1)
    # ADR-093: a coin whose pool holds less than this at the buy is skipped.
    min_liquidity_usd: float = Field(default=16_000, ge=0)
    # ADR-098: a held coin without a price for this long is closed at zero.
    unpriced_close_min: float = Field(default=30, gt=0)


class FollowParams(BaseModel):
    """Resolved settings of the lane (every risk and cost value approved)."""

    version: int
    starting_balance_usd: Decimal
    position_pct_of_equity: Decimal
    max_open_positions: int
    stop_loss_pct: Decimal
    take_profit_xs: list[Decimal]
    take_profit_close_pct: list[Decimal]
    time_stop_min: Decimal
    hold_max_min: Decimal
    hold_price_drop_pct: Decimal
    hold_pool_drop_pct: Decimal
    swap_fee_pct: Decimal
    network_fee_usd: Decimal
    filters: FollowFilters


RISK_KEYS = (
    "starting_balance_usd",
    "position_pct_of_equity",
    "max_open_positions",
    "stop_loss_pct",
    "take_profit_xs",
    "take_profit_close_pct",
    "time_stop_min",
    "hold_max_min",
    "hold_price_drop_pct",
    "hold_pool_drop_pct",
)
COST_KEYS = ("swap_fee_pct", "network_fee_usd")


def load_follow_params(path: Path) -> FollowParams:
    """
    Load ``configs/meme/follow.yaml``; a TBD or unapproved value fails closed.

    Raises:
        FollowConfigUnresolvedError: If any risk or cost value is not approved.
    """
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    values: dict[str, Any] = {}
    missing = []
    for section, keys in (("risk", RISK_KEYS), ("costs", COST_KEYS)):
        for key in keys:
            entry = (raw.get(section) or {}).get(key) or {}
            if entry.get("status") != "approved" or entry.get("value") in (None, "TBD"):
                missing.append(key)
            else:
                values[key] = entry["value"]
    if missing:
        raise FollowConfigUnresolvedError(f"not approved: {', '.join(missing)}")
    params = FollowParams.model_validate(
        {**values, "version": raw["version"], "filters": raw["filters"]}
    )
    if len(params.take_profit_xs) != len(params.take_profit_close_pct):
        raise ValueError("take_profit_xs and take_profit_close_pct must pair up")
    if params.hold_max_min < params.time_stop_min:
        raise ValueError("hold_max_min must not be below time_stop_min")
    return params
