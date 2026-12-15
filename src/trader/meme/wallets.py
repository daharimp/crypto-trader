"""Smart-wallet scores and the scam-wallet set, built only from recorded events (ADR-067).

Both books learn in event-time order, so a replay never uses a trade or a rug before it
happened (no lookahead).

- ``WalletBook``: per wallet and coin, what it bought and sold (USD). A coin counts as a win
  when the wallet sold at least ``win_multiple`` times what it paid. A wallet is *smart* once it
  has traded ``min_tokens`` coins with sells, wins at least ``min_win_rate`` of them, is up in
  total, and does not trade more coins a day than ``max_tokens_per_day`` (sniper and bump bots
  touch hundreds).
- ``ScamBook``: creators and insider holders of coins that rugged (RugCheck said so, or the
  pool's liquidity fell below a fraction of its peak). A new coin tied to any of them is skipped.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any


@dataclass
class _Position:
    bought_usd: float = 0.0
    sold_usd: float = 0.0


@dataclass
class WalletStats:
    """One wallet's record, for status output and tests."""

    tokens: int
    closed: int
    wins: int
    profit_usd: float
    win_rate: float
    smart: bool


@dataclass
class WalletBook:
    """Learns wallet results from ``TRADES`` events."""

    min_tokens: int
    min_win_rate: float
    win_multiple: float
    max_tokens_per_day: int
    _books: dict[str, dict[str, _Position]] = field(default_factory=lambda: defaultdict(dict))
    _days: dict[tuple[str, str], set[str]] = field(default_factory=lambda: defaultdict(set))
    _busiest: dict[str, int] = field(default_factory=dict)

    def add_trades(self, token: str, trades: list[dict[str, Any]]) -> None:
        """Record one ``TRADES`` batch for ``token``."""
        for t in trades:
            wallet, usd = t.get("wallet"), t.get("usd")
            if not wallet or usd is None:
                continue
            pos = self._books[wallet].setdefault(token, _Position())
            if t.get("kind") == "buy":
                pos.bought_usd += float(usd)
            else:
                pos.sold_usd += float(usd)
            day = self._days[(wallet, str(t.get("ts") or "")[:10])]
            day.add(token)
            self._busiest[wallet] = max(self._busiest.get(wallet, 0), len(day))

    def stats(self, wallet: str) -> WalletStats:
        """Current record of ``wallet``."""
        book = self._books.get(wallet, {})
        closed = [p for p in book.values() if p.bought_usd > 0 and p.sold_usd > 0]
        wins = sum(1 for p in closed if p.sold_usd >= self.win_multiple * p.bought_usd)
        profit = sum(p.sold_usd - p.bought_usd for p in closed)
        rate = wins / len(closed) if closed else 0.0
        busiest = self._busiest.get(wallet, 0)
        smart = (
            len(closed) >= self.min_tokens
            and rate >= self.min_win_rate
            and profit > 0
            and busiest <= self.max_tokens_per_day
        )
        return WalletStats(len(book), len(closed), wins, round(profit, 2), round(rate, 3), smart)

    def is_smart(self, wallet: str) -> bool:
        """True when ``wallet`` has a proven record (see module docstring)."""
        return wallet in self._books and self.stats(wallet).smart

    def smart_wallets(self) -> list[str]:
        """Every wallet that counts as smart now."""
        return [w for w in self._books if self.is_smart(w)]


@dataclass
class ScamBook:
    """Wallets tied to coins that rugged."""

    wallets: set[str] = field(default_factory=set)
    rugged_tokens: set[str] = field(default_factory=set)
    _ties: dict[str, set[str]] = field(default_factory=dict)

    def note_safety(self, token: str, safety: dict[str, Any]) -> None:
        """Remember who is tied to ``token`` (its creator and insider holders)."""
        tied = {safety.get("creator")} | {
            h.get("owner") for h in safety.get("top_holders") or [] if h.get("insider")
        }
        self._ties[token] = {w for w in tied if w} | self._ties.get(token, set())
        if safety.get("rugged"):
            self.mark_rugged(token)

    def mark_rugged(self, token: str) -> None:
        """Flag ``token`` as rugged and every wallet tied to it as a scam wallet."""
        self.rugged_tokens.add(token)
        self.wallets |= self._ties.get(token, set())

    def is_tainted(self, token: str, safety: dict[str, Any]) -> bool:
        """True when the coin's creator or any top holder is a known scam wallet."""
        if token in self.rugged_tokens:
            return True
        people = {safety.get("creator")} | {h.get("owner") for h in safety.get("top_holders") or []}
        return bool(people & self.wallets)
