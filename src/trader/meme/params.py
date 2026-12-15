"""Moonbot settings (ADR-069): the meme coin paper bot. PAPER ONLY.

Risk and cost values carry their approval like the perps configs (``PerpValue``): each is either
``TBD`` (unresolved) or owner-approved with who and when. Any ``TBD`` stops the bot (exit 3).
Filters (which coins are eligible) are research settings, not risk values, and are plain
numbers.
"""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field

from trader.meme.signals import SignalSettings
from trader.perps.params import PerpValue

RISK_KEYS = (
    "starting_balance_usd",
    "position_pct_of_equity",
    "stop_loss_pct",
    "max_open_positions",
    "daily_loss_limit_pct",
    "take_profit_1_x",
    "take_profit_1_close_pct",
    "take_profit_2_x",
    "take_profit_2_close_pct",
    "trail_pct_after_tp2",
    "time_stop_hours",
    "time_stop_min_gain_pct",
)
COST_KEYS = ("swap_fee_pct", "network_fee_usd")
# Optional (ADR-075): with it, ``position_pct_of_equity`` is the largest buy and the entry score
# picks the size between this and that; without it every buy is ``position_pct_of_equity``.
MIN_SIZE_KEY = "min_position_pct_of_equity"


class MoonbotConfigUnresolvedError(ValueError):
    """A risk or cost value is still TBD; the bot must not run (exit 3)."""


class Filters(BaseModel):
    """Which coins Moonbot may buy (ADR-069). Research settings, not risk values."""

    model_config = ConfigDict(extra="forbid")

    min_age_min: float = Field(ge=0)
    min_liquidity_usd: float = Field(ge=0)
    max_run_up_x: float = Field(gt=1)
    require_mint_revoked: bool
    require_freeze_revoked: bool
    max_top10_pct: float = Field(gt=0, le=100)
    min_lp_locked_pct: float = Field(ge=0, le=100)
    max_insider_networks: int = Field(ge=0)
    rug_liquidity_fraction: float = Field(gt=0, lt=1)
    scam_early_min: float = Field(gt=0)
    scam_min_dump_usd: float = Field(ge=0)
    wallet_min_tokens: int = Field(ge=1)
    wallet_min_win_rate: float = Field(ge=0, le=1)
    wallet_win_multiple: float = Field(gt=1)
    wallet_max_tokens_per_day: int = Field(ge=1)


class MoonbotConfigFile(BaseModel):
    """Shape of ``configs/meme/moonbot.yaml``."""

    model_config = ConfigDict(extra="forbid")

    schema_version: Literal["1.0.0"]
    kind: Literal["MoonbotConfig"]
    version: int = Field(ge=1)
    mode: Literal["paper"]
    risk: dict[str, PerpValue]
    costs: dict[str, PerpValue]
    filters: Filters
    signals: SignalSettings


class MoonbotParams(BaseModel):
    """Resolved numbers the engine uses (every value approved)."""

    model_config = ConfigDict(frozen=True)

    version: int
    starting_balance_usd: Decimal
    position_pct_of_equity: Decimal
    stop_loss_pct: Decimal
    max_open_positions: int
    daily_loss_limit_pct: Decimal
    take_profit_1_x: Decimal
    take_profit_1_close_pct: Decimal
    take_profit_2_x: Decimal
    take_profit_2_close_pct: Decimal
    trail_pct_after_tp2: Decimal
    time_stop_hours: Decimal
    time_stop_min_gain_pct: Decimal
    swap_fee_pct: Decimal
    network_fee_usd: Decimal
    filters: Filters
    min_position_pct_of_equity: Decimal | None = None
    signals: SignalSettings


def load_moonbot_file(path: Path) -> MoonbotConfigFile:
    """Read and validate the file (TBD values allowed here)."""
    return MoonbotConfigFile.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))


def unresolved(cfg: MoonbotConfigFile) -> list[str]:
    """Risk and cost keys that are missing or still TBD."""
    out = [k for k in RISK_KEYS if k not in cfg.risk or cfg.risk[k].value == "TBD"]
    if MIN_SIZE_KEY in cfg.risk and cfg.risk[MIN_SIZE_KEY].value == "TBD":
        out.append(MIN_SIZE_KEY)
    return out + [k for k in COST_KEYS if k not in cfg.costs or cfg.costs[k].value == "TBD"]


def load_moonbot_params(path: Path) -> MoonbotParams:
    """
    Load the settings and refuse to resolve while any risk or cost value is TBD.

    Args:
        path (Path): ``configs/meme/moonbot.yaml`` (or a research copy).

    Returns:
        MoonbotParams: Every value resolved.

    Raises:
        MoonbotConfigUnresolvedError: If a risk or cost value is missing or TBD.
    """
    cfg = load_moonbot_file(path)
    missing = unresolved(cfg)
    if missing:
        raise MoonbotConfigUnresolvedError(f"unresolved Moonbot values: {', '.join(missing)}")
    values: dict[str, Any] = {k: cfg.risk[k].value for k in RISK_KEYS}
    values |= {k: cfg.costs[k].value for k in COST_KEYS}
    values["max_open_positions"] = int(values["max_open_positions"])
    if unknown := sorted(set(cfg.risk) - {*RISK_KEYS, MIN_SIZE_KEY}):
        # Reason: a misspelled optional key would otherwise switch its range off silently.
        raise ValueError(f"unknown Moonbot risk settings: {unknown}")
    if MIN_SIZE_KEY in cfg.risk:
        low = Decimal(cfg.risk[MIN_SIZE_KEY].value)
        if not Decimal(0) < low <= Decimal(values["position_pct_of_equity"]):
            raise ValueError(f"{MIN_SIZE_KEY} must be positive and at most position_pct_of_equity")
        values[MIN_SIZE_KEY] = low
    return MoonbotParams(version=cfg.version, filters=cfg.filters, signals=cfg.signals, **values)
