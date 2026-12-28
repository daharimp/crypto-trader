"""How long a held coin has gone without a price while the feed was working (ADR-098)."""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import dataclass, field
from datetime import datetime

# Prices arrive every 20 s. A longer silence is an outage, and counts as at most this much.
MAX_GAP_S = 60.0


@dataclass
class UnpricedClock:
    """Counts, per held coin, the minutes in which other coins were priced and it was not."""

    limit_min: float
    since: str | None = None  # nothing counts before this time; None counts throughout
    last: str | None = None
    waited_s: dict[str, float] = field(default_factory=dict)

    def tick(self, now: str, priced: str, held: Collection[str]) -> list[str]:
        """
        Record one price and return the held coins that have reached the limit.

        Args:
            now (str): Time of the price.
            priced (str): The coin it is for; its count starts again.
            held (Collection[str]): Coins the lane holds.

        Returns:
            list[str]: Held coins without a price for ``limit_min`` minutes of working feed.
        """
        # Reason: a feed outage or a restart leaves every coin without a price. Only time in
        # which the feed priced something says that this coin in particular is gone.
        gap = 0.0
        if self.last is not None:
            delta = datetime.fromisoformat(now) - datetime.fromisoformat(self.last)
            gap = min(max(delta.total_seconds(), 0.0), MAX_GAP_S)
        self.last = now
        if self.since is not None and now < self.since:
            return []
        # Reason: one answer prices many coins at the same time, one row each. Judging only what
        # was due before this answer lets a price later in the answer that reaches the limit count.
        limit = self.limit_min * 60
        due = [m for m in held if gap and m != priced and self.waited_s.get(m, 0.0) >= limit]
        self.waited_s = {m: self.waited_s.get(m, 0.0) + gap for m in held if m != priced}
        return due
