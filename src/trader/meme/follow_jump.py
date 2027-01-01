"""Whether a pool can have made a price jump that a second quote repeats (ADR-111)."""

from __future__ import annotations

from dataclasses import dataclass
from math import sqrt

# How much of the expected pool growth is enough: real pools drift from the formula when
# liquidity is added or removed between two quotes.
TOLERANCE = 0.25


@dataclass(frozen=True)
class JumpCheck:
    """Refuses a repeated jump that the pool's size contradicts."""

    since: str | None  # not applied before this time; None = never

    def refuses(
        self, now: str, last_price: float, price: float, last_pool: float, pool: float
    ) -> bool:
        """
        True when the pool is far too small for the new price.

        In a constant-product pool a price N times higher means a pool worth about sqrt(N)
        times more dollars, because buyers must have paid that money in.

        Args:
            now (str): Time of the quote.
            last_price (float): Last accepted price.
            price (float): The repeated, much higher price.
            last_pool (float): Pool size in USD at the last accepted price.
            pool (float): Pool size in USD with the new quote.

        Returns:
            bool: True to keep ignoring the quote.
        """
        if self.since is None or now < self.since or last_price <= 0 or last_pool <= 0:
            return False
        return pool < last_pool * sqrt(price / last_price) * TOLERANCE
