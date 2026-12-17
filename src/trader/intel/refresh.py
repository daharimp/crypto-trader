"""Hourly market-intel refresh from the perps main loops (ADR-073 amendment). Paper only.

Before this, the snapshot (``market.collect``) was taken only when the macro analyst
refreshed, which needs an AI request. With every bot flat and no signal nothing was asked, so
the numbers went stale for hours (Dec 17 2026: none from 16:07 UTC on). Now every perps
service calls ``refresh_if_stale`` once a minute; the first one in a new UTC hour takes the
snapshot and a lock makes the others skip. Advisory only: nothing here can touch a trade.
"""

from __future__ import annotations

import fcntl
import json
from collections.abc import Callable, Iterable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from trader.intel import market

# Reason: a snapshot stamped slightly ahead of the clock (another container's clock) still
# counts; one far in the future is treated as broken and replaced.
CLOCK_SLACK = timedelta(minutes=5)


def refreshed_this_hour(path: Path, now: datetime) -> bool:
    """
    Whether the saved snapshot was taken in the current UTC hour.

    Args:
        path (Path): ``state/market-intel.json``.
        now (datetime): Current time.

    Returns:
        bool: False when the file is missing, unreadable, older or far in the future.
    """
    try:
        saved = json.loads(path.read_text(encoding="utf-8"))
        as_of = datetime.fromisoformat(str(saved["as_of_utc"])).astimezone(UTC)
    except (OSError, ValueError, KeyError, TypeError):
        return False
    hour = now.astimezone(UTC).replace(minute=0, second=0, microsecond=0)
    return hour <= as_of <= now + CLOCK_SLACK


def refresh_if_stale(
    root: Path,
    coins: Iterable[str],
    news: Callable[[], dict[str, Any]] | None = None,
    post: market.Post = market._post,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> bool:
    """
    Take a fresh snapshot unless one was already taken in this UTC hour.

    Args:
        root (Path): Data root.
        coins (Iterable[str]): Coins to cover.
        news (Callable | None): Headline and Fear & Greed source.
        post (Post): Hyperliquid info client (tests).
        clock (Callable): Wall clock (tests).

    Returns:
        bool: True when this call wrote a new snapshot.
    """
    path = root / "state" / "market-intel.json"
    if refreshed_this_hour(path, clock()):
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    with (root / "state" / "market-intel.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return False  # Reason: another service is refreshing right now
        try:
            # Reason: re-check under the lock; another service may have just finished.
            if refreshed_this_hour(path, clock()):
                return False
            market.collect(root, coins, news, post, clock)
            return True
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)
