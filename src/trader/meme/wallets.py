"""Smart-wallet scores and the scam-wallet set, built only from recorded events (ADR-069).

Both books learn in event-time order, so a replay never uses a trade or a rug before it
happened (no lookahead).

- ``WalletBook``: per wallet and coin, what it bought and sold (USD). A coin counts as a win
  when the wallet sold at least ``win_multiple`` times what it paid. A wallet is *smart* once it
  has traded ``min_tokens`` coins with sells, wins at least ``min_win_rate`` of them, is up in
  total, and does not trade more coins a day than ``max_tokens_per_day`` (sniper and bump bots
  touch hundreds).
- ``ScamBook``: creators and insider holders of coins that rugged (RugCheck said so, or the
  pool's liquidity fell below a fraction of its peak), plus "early dumpers" (ADR-071): wallets
  that bought within the first minutes of a coin that later rugged and sold at least a set
  amount of it. A new coin whose creator or top holder is any of them is skipped. Each wallet
  keeps the reasons it was flagged, for reviews and the dashboard.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime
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
    """Wallets tied to coins that rugged, with why each was flagged."""

    early_min: float = 15.0
    min_dump_usd: float = 500.0
    reasons: dict[str, set[str]] = field(default_factory=dict)
    rugged_tokens: set[str] = field(default_factory=set)
    _ties: dict[str, dict[str, str]] = field(default_factory=dict)
    _early: dict[str, set[str]] = field(default_factory=dict)
    _sold: dict[str, dict[str, float]] = field(default_factory=dict)

    @property
    def wallets(self) -> set[str]:
        """Every flagged wallet."""
        return set(self.reasons)

    def _flag(self, wallet: str, reason: str) -> None:
        self.reasons.setdefault(wallet, set()).add(reason)

    def note_safety(self, token: str, safety: dict[str, Any]) -> None:
        """Remember who is tied to ``token`` (its creator and insider holders)."""
        ties = self._ties.setdefault(token, {})
        if safety.get("creator"):
            ties[safety["creator"]] = "creator"
        for h in safety.get("top_holders") or []:
            if h.get("insider") and h.get("owner"):
                ties.setdefault(h["owner"], "insider")
        if token in self.rugged_tokens:
            self._flag_ties(token)
        if safety.get("rugged"):
            self.mark_rugged(token)

    def note_trades(self, token: str, created: str | None, trades: list[dict[str, Any]]) -> None:
        """Remember early buyers and how much each wallet sold of ``token``."""
        start = _when(created)
        early = self._early.setdefault(token, set())
        sold = self._sold.setdefault(token, {})
        for t in trades:
            wallet = t.get("wallet")
            if not wallet:
                continue
            if t.get("kind") == "sell":
                sold[wallet] = sold.get(wallet, 0.0) + float(t.get("usd") or 0.0)
            elif start is not None and (when := _when(t.get("ts"))) is not None:
                if (when - start).total_seconds() / 60 <= self.early_min:
                    early.add(wallet)
        if token in self.rugged_tokens:
            self._flag_dumpers(token)

    def _flag_ties(self, token: str) -> None:
        for wallet, why in self._ties.get(token, {}).items():
            self._flag(wallet, why)

    def _flag_dumpers(self, token: str) -> None:
        sold = self._sold.get(token, {})
        for wallet in self._early.get(token, set()):
            if sold.get(wallet, 0.0) >= self.min_dump_usd:
                self._flag(wallet, "early_dumper")

    def mark_rugged(self, token: str) -> None:
        """Flag ``token`` as rugged and every wallet tied to it as a scam wallet."""
        self.rugged_tokens.add(token)
        self._flag_ties(token)
        self._flag_dumpers(token)

    def is_tainted(self, token: str, safety: dict[str, Any]) -> bool:
        """True when the coin's creator or any top holder is a known scam wallet."""
        if token in self.rugged_tokens:
            return True
        people = {safety.get("creator")} | {h.get("owner") for h in safety.get("top_holders") or []}
        return bool(people & self.reasons.keys())

    def counts(self) -> dict[str, int]:
        """How many wallets carry each reason."""
        out: dict[str, int] = {}
        for why in self.reasons.values():
            for r in why:
                out[r] = out.get(r, 0) + 1
        return dict(sorted(out.items()))


def _when(value: Any) -> datetime | None:
    if not value:
        return None
    return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
