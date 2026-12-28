"""Wallet watch service (ADR-085): every trade a followed wallet makes, as it lands. READ-ONLY.

It listens on the public Solana network feed (``logsSubscribe`` with ``mentions``: one
subscription per followed wallet, free, no key) and reads each new transaction once
(``getTransaction``). The wallet's token and SOL balance changes say what it bought or sold,
so it works the same on pump.fun, Bonk, Raydium, Meteora, PumpSwap or any other launchpad or
DEX. For coins a followed wallet bought in the last hour it also reads DexScreener prices,
so the wallet-follow lane (``follow.py``) can fill and exit on paper.

It holds no keys and signs nothing; it cannot trade. Followed wallets come from
``data/state/meme-follow-wallets.json`` (Moonbot writes it) plus ``extra_wallets`` in
``configs/meme/watch.yaml``. Events go to ``data/meme/watch/<YYYY-MM-DD>.jsonl``:

- ``WALLET_TRADE``: wallet, coin, buy or sell, tokens, SOL, signature.
- ``PRICE``: a coin's DexScreener price, liquidity and pair age.
- ``HOLD_WATCH``: a coin the lane sold that keeps being priced for the hold study (ADR-099).
- ``HOLDERS``: the top holders of a coin the lane just bought or sold (RugCheck, ADR-099).
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, ConfigDict, Field

WSOL = "So11111111111111111111111111111111111111112"
LAMPORTS = 1_000_000_000
MAX_HOLD_COINS = 30  # one more DexScreener call per round at most


class WatchSettings(BaseModel):
    """``configs/meme/watch.yaml``. Data collection only: nothing here is a risk value."""

    model_config = ConfigDict(extra="forbid")

    schema_version: str
    rpc_http: str
    rpc_ws: str
    max_wallets: int = Field(gt=0)
    tx_reads_per_s: float = Field(gt=0)
    price_every_s: float = Field(gt=0)
    price_for_min: float = Field(gt=0)
    max_priced_coins: int = Field(gt=0)
    follow_list_every_s: float = Field(gt=0)
    min_sol: float = Field(ge=0)
    reconnect_max_s: float = Field(gt=0)
    extra_wallets: list[str] = Field(default_factory=list)
    # Lag guards (2026-12-17: the first night queued 3,171 reads, about 25 minutes behind).
    max_queue_s: float = Field(default=20, gt=0)
    max_swaps_per_hour: int = Field(default=60, gt=0)


def load_watch_settings(path: Path) -> WatchSettings:
    """Load and validate the watch settings (missing values fail closed)."""
    return WatchSettings.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))


def _amount(balance: dict[str, Any]) -> float:
    ui = balance.get("uiTokenAmount") or {}
    try:
        return float(ui.get("uiAmountString") or ui.get("uiAmount") or 0.0)
    except (TypeError, ValueError):
        return 0.0


TRADE_WORDS = ("instruction: buy", "instruction: sell", "swap", "route")


def looks_like_trade(logs: list[str] | None) -> bool:
    """
    True when a transaction's program logs look like a buy, sell or swap.

    Reason: a followed wallet's transfers, token-account housekeeping and spam airdrops also
    mention it; reading each of those cost a slot in the read queue and made the watch fall
    behind. Every launchpad and DEX logs ``Instruction: Buy``/``Sell`` or a swap/route.
    """
    return any(w in str(line).lower() for line in logs or [] for w in TRADE_WORDS)


def _key(entry: Any) -> str:
    return str(entry.get("pubkey") if isinstance(entry, dict) else entry)


def parse_transaction(result: dict[str, Any] | None, wallet: str) -> list[dict[str, Any]]:
    """
    What ``wallet`` bought or sold in one transaction, from its balance changes.

    Args:
        result (dict[str, Any] | None): ``getTransaction`` result (``jsonParsed``).
        wallet (str): The followed wallet.

    Returns:
        list[dict[str, Any]]: One row per coin whose balance moved: ``mint``, ``side``,
        ``tokens`` (absolute change) and ``sol`` (SOL paid on a buy, received on a sell,
        network fees included). Empty for failed transactions and plain transfers.
    """
    if not result or not isinstance(result.get("meta"), dict):
        return []
    meta = result["meta"]
    if meta.get("err") is not None:
        return []
    keys = [
        _key(k)
        for k in ((result.get("transaction") or {}).get("message") or {}).get("accountKeys") or []
    ]
    sol = 0.0
    if wallet in keys:
        i = keys.index(wallet)
        pre, post = meta.get("preBalances") or [], meta.get("postBalances") or []
        if i < len(pre) and i < len(post):
            sol = (post[i] - pre[i]) / LAMPORTS
    change: dict[str, float] = {}
    for sign, rows in ((-1.0, meta.get("preTokenBalances")), (1.0, meta.get("postTokenBalances"))):
        for b in rows or []:
            if b.get("owner") == wallet and b.get("mint"):
                change[b["mint"]] = change.get(b["mint"], 0.0) + sign * _amount(b)
    # Reason: wrapped SOL in the wallet's own token account is SOL too.
    sol += change.pop(WSOL, 0.0)
    out = []
    for mint, delta in change.items():
        if abs(delta) <= 0:
            continue
        side = "buy" if delta > 0 else "sell"
        # Reason: a buy must cost SOL and a sell must bring SOL in; anything else is a
        # transfer, an airdrop or a token-for-token swap, which the lane does not follow.
        if (side == "buy" and sol >= 0) or (side == "sell" and sol <= 0):
            continue
        out.append({"mint": mint, "side": side, "tokens": abs(delta), "sol": round(abs(sol), 9)})
    # Reason: one SOL change cannot be split between coins; follow single-coin trades only.
    return out if len(out) == 1 else []


def _ts(value: str) -> datetime:
    return datetime.fromisoformat(value)


@dataclass
class WatchState:
    """The service's bookkeeping. Pure logic: the network loop feeds it."""

    s: WatchSettings
    followed: list[str] = field(default_factory=list)
    seen: dict[str, None] = field(default_factory=dict)  # signatures already read
    recent: dict[str, str] = field(default_factory=dict)  # mint -> last followed buy time
    counts: dict[str, int] = field(default_factory=dict)
    muted: set[str] = field(default_factory=set)  # bot-like wallets, no longer followed
    swaps: dict[str, list[float]] = field(default_factory=dict)  # wallet -> recent swap times
    open_coins: list[str] = field(default_factory=list)  # coins the follow lane holds now
    hold_coins: list[str] = field(default_factory=list)  # sold coins the hold study still follows
    snapped: dict[tuple[str, str], None] = field(default_factory=dict)  # (coin, "open"/"sale")

    def _count(self, key: str, n: int = 1) -> None:
        self.counts[key] = self.counts.get(key, 0) + n

    def load_followed(self, path: Path) -> bool:
        """
        Read Moonbot's follow list plus the extra wallets; True when the set changed.

        A missing or half-written file keeps the old list.
        """
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            listed = [str(w) for w in data.get("wallets") or []]
        except (OSError, ValueError, AttributeError):
            listed = [w for w in self.followed if w not in self.s.extra_wallets]
        merged = dict.fromkeys(self.s.extra_wallets + listed)
        wallets = [w for w in merged if w not in self.muted][: self.s.max_wallets]
        changed = wallets != self.followed
        self.followed = wallets
        return changed

    def load_open(self, path: Path) -> None:
        """
        Read the coins the follow lane holds (its summary file), so they keep being priced.

        A missing or unreadable file keeps the last list.
        """
        # Reason: ``recent`` lives in memory, so a restart forgot every coin bought before it.
        # Three positions lost their price that way on Dec 17 and 18; the lane acts only on
        # prices, so their stop and time limit could not run (ADR-094).
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            self.open_coins = [str(r["mint"]) for r in data["open"]]
            hold = (data.get("hold_study") or {}).get("watching") or []
            self.hold_coins = [str(m) for m in hold][:MAX_HOLD_COINS]
        except (OSError, ValueError, KeyError, TypeError):
            return

    def new_snapshots(self) -> list[tuple[str, str]]:
        """Coins just bought (``open``) or just sold (``sale``) whose holders to read, once each."""
        wanted = [(m, "open") for m in self.open_coins] + [(m, "sale") for m in self.hold_coins]
        new = [w for w in wanted if w not in self.snapped]
        for w in new:
            self.snapped[w] = None
        while len(self.snapped) > 5000:
            self.snapped.pop(next(iter(self.snapped)))
        return new

    def note_swap(self, wallet: str, clock_s: float) -> bool:
        """
        Count one trade-like transaction; True when the wallet has just been muted.

        A wallet with more than ``max_swaps_per_hour`` trades in an hour is a bot (sniper, MEV
        or market maker), not a player to copy, and its flood would delay everyone else's.
        """
        if wallet in self.s.extra_wallets or wallet in self.muted:
            return False
        times = [t for t in self.swaps.get(wallet, []) if clock_s - t < 3600] + [clock_s]
        self.swaps[wallet] = times
        if len(times) > self.s.max_swaps_per_hour:
            self.muted.add(wallet)
            self.swaps.pop(wallet, None)
            self._count("muted")
            return True
        return False

    def is_new(self, sig: str) -> bool:
        """True the first time a signature is seen (a wallet pair can share one)."""
        if sig in self.seen:
            return False
        self.seen[sig] = None
        if len(self.seen) > 20000:
            self.seen.pop(next(iter(self.seen)))
        return True

    def on_transaction(
        self, wallet: str, sig: str, result: dict[str, Any] | None, now: str
    ) -> list[dict[str, Any]]:
        """``WALLET_TRADE`` rows for one transaction of a followed wallet."""
        rows = []
        for t in parse_transaction(result, wallet):
            if t["sol"] < self.s.min_sol:
                continue
            if t["side"] == "buy":
                self.recent[t["mint"]] = now
            # Reason: the slot lets later analysis group same-block buys (bundlers, ADR-085).
            slot = (result or {}).get("slot")
            row = {"type": "WALLET_TRADE", "ts": now, "wallet": wallet, "sig": sig, "slot": slot}
            block_time = (result or {}).get("blockTime")
            if block_time:
                # Reason: how far behind the chain this trade was seen; the lane skips old ones.
                row["lag_s"] = round(_ts(now).timestamp() - float(block_time), 1)
            rows.append({**row, **t})
            self._count("trades")
        return rows

    def coins_to_price(self, now: str) -> list[str]:
        """
        Coins the lane holds, then those bought within ``price_for_min``, newest first.

        The hold study's coins (ADR-099) come on top of the cap, so they never push out a coin
        the lane may buy.
        """
        horizon = self.s.price_for_min * 60
        for mint, when in list(self.recent.items()):
            if (_ts(now) - _ts(when)).total_seconds() > horizon:
                del self.recent[mint]
        newest = sorted(self.recent, key=lambda m: self.recent[m], reverse=True)
        coins = list(dict.fromkeys(self.open_coins + newest))[: self.s.max_priced_coins]
        return list(dict.fromkeys(coins + self.hold_coins))

    def on_prices(self, pairs: dict[str, dict[str, Any]], now: str) -> list[dict[str, Any]]:
        """``PRICE`` rows from a DexScreener answer."""
        rows = []
        for mint, p in pairs.items():
            if not p.get("price_usd"):
                continue
            rows.append(
                {
                    "type": "PRICE",
                    "ts": now,
                    "mint": mint,
                    "price_usd": p["price_usd"],
                    "liquidity_usd": p.get("liquidity_usd"),
                    "dex": p.get("dex"),
                    "pair": p.get("pair"),
                    "pair_created_ms": p.get("pair_created_ms"),
                }
            )
        self._count("prices", len(rows))
        return rows
