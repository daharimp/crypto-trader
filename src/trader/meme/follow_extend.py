"""The follow lane's adaptive hold between its time limit and its longest hold (ADR-100, UD-48)."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class AdaptiveHold:
    """What ends a hold past the time limit, besides the lane's other exits."""

    limit_min: float  # the time limit: the hold starts here
    max_min: float  # and always ends here
    price_drop_pct: float  # below the highest price since the limit
    pool_drop_pct: float  # below the pool's size at the limit
    since: str | None  # no hold starts before this time; None = never

    def starts(self, now: str) -> bool:
        """True when a coin that reaches the time limit now may be held on."""
        return self.since is not None and now >= self.since

    def ends(
        self, age_min: float, price: float, high: float, pool: float, pool_at_limit: float
    ) -> str | None:
        """
        Why a held-on coin must be sold now, or None to keep holding.

        Args:
            age_min (float): Minutes since the buy.
            price (float): Price now.
            high (float): Highest price since the time limit.
            pool (float): Pool size now, in USD.
            pool_at_limit (float): Pool size at the time limit.

        Returns:
            str | None: ``time_stop``, ``hold_price`` or ``hold_pool``.
        """
        if age_min >= self.max_min:
            return "time_stop"
        if price <= high * (1 - self.price_drop_pct / 100):
            return "hold_price"
        if pool <= pool_at_limit * (1 - self.pool_drop_pct / 100):
            return "hold_pool"
        return None
