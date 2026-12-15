"""Moonbot's entry score (ADR-070): market first, wallets and social attention as extra weight.

The owner's rule (2026-12-15): trades are decided mostly by volume, liquidity, buy pressure,
VWAP and ordinary momentum, with social attention on top; proven wallets only add weight and
never trigger a trade alone. Each check below is worth a set number of points
(``configs/meme/moonbot.yaml`` ``signals``). A coin qualifies when its total reaches
``min_score`` *and* its market checks alone reach ``min_market_score``.

Solana meme coins trade in AMM pools, so there is no order book or liquidity heat map to read:
pool depth (liquidity, and whether it grows) and the buy/sell flow stand in for them.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

MARKET_CHECKS = (
    "volume_turnover",
    "volume_rising",
    "buy_pressure",
    "liquidity_growing",
    "above_vwap",
    "momentum",
)
EXTRA_CHECKS = ("smart_wallet_early", "smart_wallet_large_buy", "x_account", "website", "boosted")


class SignalSettings(BaseModel):
    """Points and thresholds for the entry score. Strategy settings, not risk values."""

    model_config = ConfigDict(extra="forbid")

    min_score: float = Field(gt=0)
    min_market_score: float = Field(gt=0)
    points: dict[str, float]
    min_turnover_m5: float = Field(gt=0)
    min_volume_rise_x: float = Field(gt=0)
    min_buy_share_m5: float = Field(gt=0, lt=1)
    min_buys_m5: int = Field(ge=0)
    liquidity_lookback_min: float = Field(gt=0)
    max_vwap_stretch_x: float = Field(gt=1)
    early_wallet_min: float = Field(gt=0)
    large_buy_usd: float = Field(gt=0)

    def model_post_init(self, _ctx: Any) -> None:
        """Every check has points, and no unknown check is named."""
        expected = set(MARKET_CHECKS + EXTRA_CHECKS)
        if set(self.points) != expected:
            missing, extra = expected - set(self.points), set(self.points) - expected
            raise ValueError(f"signals.points: missing {sorted(missing)}, unknown {sorted(extra)}")


def _ts(value: Any) -> datetime:
    return datetime.fromisoformat(str(value).replace("Z", "+00:00"))


@dataclass
class PoolSignals:
    """What the score needs from one pool's history."""

    history: deque[tuple[datetime, float]] = field(default_factory=lambda: deque(maxlen=200))
    vwap_num: float = 0.0
    vwap_den: float = 0.0
    last_ts: datetime | None = None
    last: dict[str, Any] = field(default_factory=dict)
    early_wallets: set[str] = field(default_factory=set)
    large_buy_wallets: set[str] = field(default_factory=set)

    def vwap(self) -> float | None:
        """Volume-weighted average price since the pool was first seen."""
        return self.vwap_num / self.vwap_den if self.vwap_den > 0 else None

    def add_snapshot(self, e: dict[str, Any]) -> None:
        """
        Fold one recorder snapshot in.

        Args:
            e (dict[str, Any]): A ``SNAPSHOT`` event that is not ``missing``.
        """
        now = _ts(e["ts"])
        price, vol = e.get("price_usd"), e.get("volume_m5_usd") or 0.0
        # Reason: each snapshot carries the last 5 minutes' volume; weighting by the minutes
        # since the previous snapshot (at most 5) counts each minute's trading about once.
        gap = 5.0 if self.last_ts is None else (now - self.last_ts).total_seconds() / 60
        if price and vol > 0:
            weight = vol * min(gap, 5.0) / 5.0
            self.vwap_num += price * weight
            self.vwap_den += weight
        if e.get("liquidity_usd") is not None:
            self.history.append((now, float(e["liquidity_usd"])))
        self.last_ts, self.last = now, e

    def note_smart_buys(
        self, buys: list[dict[str, Any]], created: str | None, s: SignalSettings
    ) -> None:
        """Remember proven wallets that bought early or bought big (extra weight only)."""
        start = _ts(created) if created else None
        for t in buys:
            if start and t.get("ts"):
                if (_ts(t["ts"]) - start).total_seconds() / 60 <= s.early_wallet_min:
                    self.early_wallets.add(t["wallet"])
            if (t.get("usd") or 0.0) >= s.large_buy_usd:
                self.large_buy_wallets.add(t["wallet"])

    def _liquidity_ago(self, minutes: float) -> float | None:
        if self.last_ts is None:
            return None
        older = [
            liq for ts, liq in self.history if (self.last_ts - ts).total_seconds() / 60 >= minutes
        ]
        return older[-1] if older else None

    def checks(self, s: SignalSettings) -> dict[str, bool]:
        """Which checks pass on the latest snapshot."""
        e = self.last
        price, liq = e.get("price_usd") or 0.0, e.get("liquidity_usd") or 0.0
        vol5, vol1h = e.get("volume_m5_usd") or 0.0, e.get("volume_h1_usd") or 0.0
        buys, sells = e.get("buys_m5") or 0, e.get("sells_m5") or 0
        old_liq = self._liquidity_ago(s.liquidity_lookback_min)
        vwap = self.vwap()
        return {
            "volume_turnover": liq > 0 and vol5 / liq >= s.min_turnover_m5,
            # Reason: 12 five-minute windows make an hour; the last 5 minutes running hotter
            # than the hour's average pace means volume is rising.
            "volume_rising": vol1h > 0 and vol5 * 12 >= vol1h * s.min_volume_rise_x,
            "buy_pressure": buys >= s.min_buys_m5
            and buys + sells > 0
            and buys / (buys + sells) >= s.min_buy_share_m5,
            "liquidity_growing": old_liq is not None and liq >= old_liq,
            "above_vwap": vwap is not None and vwap < price <= vwap * s.max_vwap_stretch_x,
            "momentum": (e.get("change_m5_pct") or 0.0) > 0 and (e.get("change_h1_pct") or 0.0) > 0,
            "smart_wallet_early": bool(self.early_wallets),
            "smart_wallet_large_buy": bool(self.large_buy_wallets),
            "x_account": bool(e.get("x_linked")),
            "website": bool(e.get("website")),
            "boosted": (e.get("boosts") or 0) > 0,
        }

    def score(self, s: SignalSettings) -> tuple[float, float, list[str]]:
        """
        Score the latest snapshot.

        Returns:
            tuple[float, float, list[str]]: Total points, market-only points, passing checks.
        """
        passed = [k for k, ok in self.checks(s).items() if ok]
        market = sum(s.points[k] for k in passed if k in MARKET_CHECKS)
        return market + sum(s.points[k] for k in passed if k in EXTRA_CHECKS), market, passed

    def qualifies(self, s: SignalSettings) -> bool:
        """Whether the score is high enough to buy (market points must carry it)."""
        total, market, _ = self.score(s)
        return total >= s.min_score and market >= s.min_market_score
