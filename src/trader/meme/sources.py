"""Keyless public market data for the meme coin recorder (ADR-066).

Three free sources, no keys, no accounts:

- GeckoTerminal: new Solana pools and a pool's last 300 trades (with the buyer's wallet).
- DexScreener: price, liquidity, volume and buy/sell counts for up to 30 tokens per call.
- RugCheck: a token's safety report (mint and freeze authority, holders, LP lock, insiders).

Fetching and parsing are split so the parsers can be tested on saved answers without network.
Each parser keeps only the fields the research needs and never raises on a missing field.
"""

from __future__ import annotations

import json
import time
import urllib.request
from collections.abc import Callable
from typing import Any

GECKO = "https://api.geckoterminal.com/api/v2/networks/solana"
DEXSCREENER = "https://api.dexscreener.com/tokens/v1/solana"
RUGCHECK = "https://api.rugcheck.xyz/v1/tokens"
TIMEOUT_S = 20
DEX_BATCH = 30  # DexScreener's limit of token addresses per call
# Quote tokens whose USD value DexScreener knows reliably: wrapped SOL, USDC, USDT. A pair
# quoted in another meme token takes that token's USD price, which can be wildly wrong.
TRUSTED_QUOTES = frozenset(
    {
        "So11111111111111111111111111111111111111112",
        "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v",
        "Es9vMFrzaCERmJfrF4H2FYD4KCoNkY11McCe8BenwNYB",
    }
)
# Reason: pool and AMM accounts hold most of the supply after launch; counting them as
# "holders" would make every coin look concentrated. RugCheck names them in knownAccounts.
POOL_ACCOUNT_TYPES = frozenset({"AMM", "LOCKER", "POOL"})

Fetcher = Callable[[str], Any]


class RateLimiter:
    """Keeps a minimum gap between calls to the same host (free tiers are per minute)."""

    def __init__(
        self,
        gaps_s: dict[str, float],
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        """
        Create a limiter.

        Args:
            gaps_s (dict[str, float]): Host key (``gecko``, ``dex``, ``rug``) to seconds.
            clock (Callable[[], float]): Monotonic clock.
            sleep (Callable[[float], None]): Sleep function.
        """
        self.gaps_s = gaps_s
        self.clock = clock
        self.sleep = sleep
        self._last: dict[str, float] = {}

    def wait(self, host: str) -> None:
        """Sleep until a call to ``host`` is allowed, then record it."""
        gap = self.gaps_s.get(host, 0.0)
        last = self._last.get(host)
        if last is not None:
            delay = last + gap - self.clock()
            if delay > 0:
                self.sleep(delay)
        self._last[host] = self.clock()


def http_get_json(url: str) -> Any:
    """
    GET a fixed public https URL and decode its JSON.

    Args:
        url (str): URL built from the constants above.

    Returns:
        Any: Decoded JSON.
    """
    req = urllib.request.Request(
        url, headers={"User-Agent": "paper-trader-research/1.0", "Accept": "application/json"}
    )
    with urllib.request.urlopen(req, timeout=TIMEOUT_S) as resp:  # noqa: S310 (fixed https)
        return json.loads(resp.read())


def _f(value: Any) -> float | None:
    try:
        return None if value is None or value == "" else float(value)
    except (TypeError, ValueError):
        return None


def _strip(raw_id: Any) -> str:
    """``solana_<address>`` -> ``<address>`` (GeckoTerminal relationship ids)."""
    return str(raw_id or "").removeprefix("solana_")


def parse_new_pools(payload: Any) -> list[dict[str, Any]]:
    """
    Parse GeckoTerminal ``/new_pools``.

    Args:
        payload (Any): Decoded answer.

    Returns:
        list[dict[str, Any]]: One dict per pool: pool, token, quote, dex, name, created_utc,
        liquidity_usd, fdv_usd, price_usd, buys_m5, sells_m5, volume_m5_usd.
    """
    out: list[dict[str, Any]] = []
    for item in (payload or {}).get("data") or []:
        a = item.get("attributes") or {}
        rel = item.get("relationships") or {}
        pool = a.get("address")
        token = _strip(((rel.get("base_token") or {}).get("data") or {}).get("id"))
        if not pool or not token:
            continue
        tx = (a.get("transactions") or {}).get("m5") or {}
        out.append(
            {
                "pool": pool,
                "token": token,
                "quote": _strip(((rel.get("quote_token") or {}).get("data") or {}).get("id")),
                "dex": ((rel.get("dex") or {}).get("data") or {}).get("id"),
                "name": str(a.get("name") or "")[:80],
                "created_utc": a.get("pool_created_at"),
                "liquidity_usd": _f(a.get("reserve_in_usd")),
                "fdv_usd": _f(a.get("fdv_usd")),
                "price_usd": _f(a.get("base_token_price_usd")),
                "buys_m5": tx.get("buys"),
                "sells_m5": tx.get("sells"),
                "volume_m5_usd": _f((a.get("volume_usd") or {}).get("m5")),
            }
        )
    return out


def parse_pairs(payload: Any, quotes: frozenset[str] | None = None) -> dict[str, dict[str, Any]]:
    """
    Parse DexScreener ``/tokens/v1/solana/<addresses>``: the deepest pair per token.

    Args:
        payload (Any): Decoded answer (a list of pairs).
        quotes (frozenset[str] | None): If given, only pairs quoted in one of these tokens.

    Returns:
        dict[str, dict[str, Any]]: Token address to its snapshot fields.
    """
    best: dict[str, dict[str, Any]] = {}
    for p in payload if isinstance(payload, list) else []:
        token = (p.get("baseToken") or {}).get("address")
        quote = (p.get("quoteToken") or {}).get("address")
        if not token or (quotes is not None and quote not in quotes):
            continue
        liq = _f((p.get("liquidity") or {}).get("usd"))
        old = best.get(token)
        if old is not None and (old["liquidity_usd"] or 0.0) >= (liq or 0.0):
            continue
        info = p.get("info") or {}
        socials = {str(x.get("type", "")).lower() for x in info.get("socials") or [] if x}
        tx5 = (p.get("txns") or {}).get("m5") or {}
        tx1 = (p.get("txns") or {}).get("h1") or {}
        best[token] = {
            "pair": p.get("pairAddress"),
            "dex": p.get("dexId"),
            "quote_token": quote,
            "price_usd": _f(p.get("priceUsd")),
            "liquidity_usd": liq,
            "fdv_usd": _f(p.get("fdv")),
            "market_cap_usd": _f(p.get("marketCap")),
            "volume_m5_usd": _f((p.get("volume") or {}).get("m5")),
            "volume_h1_usd": _f((p.get("volume") or {}).get("h1")),
            "buys_m5": tx5.get("buys"),
            "sells_m5": tx5.get("sells"),
            "buys_h1": tx1.get("buys"),
            "sells_h1": tx1.get("sells"),
            "change_m5_pct": _f((p.get("priceChange") or {}).get("m5")),
            "change_h1_pct": _f((p.get("priceChange") or {}).get("h1")),
            # Social presence (ADR-070): free attention signals DexScreener already returns.
            "x_linked": bool(socials & {"twitter", "x"}),
            "website": bool(info.get("websites")),
            "boosts": (p.get("boosts") or {}).get("active") or 0,
            # Pair launch time (ms since epoch): how early a copy trade is (ADR-085).
            "pair_created_ms": p.get("pairCreatedAt"),
        }
    return best


def parse_safety(payload: Any) -> dict[str, Any]:
    """
    Parse a RugCheck ``/report`` into the fields the scam checks need.

    Args:
        payload (Any): Decoded answer.

    Returns:
        dict[str, Any]: Authorities, holder concentration (pool accounts excluded), LP lock,
        insider and risk flags, and the top holders' owner wallets for the scam graph.
    """
    d = payload if isinstance(payload, dict) else {}
    token = d.get("token") or {}
    known = d.get("knownAccounts") or {}
    pools = {addr for addr, info in known.items() if (info or {}).get("type") in POOL_ACCOUNT_TYPES}
    pools |= {m.get("pubkey") for m in d.get("markets") or [] if m.get("pubkey")}
    holders = [
        {
            "owner": h.get("owner"),
            "pct": round(_f(h.get("pct")) or 0.0, 4),
            "insider": bool(h.get("insider")),
        }
        for h in d.get("topHolders") or []
        if h.get("owner") not in pools
    ]
    locked = [
        v
        for m in d.get("markets") or []
        if (v := _f((m.get("lp") or {}).get("lpLockedPct"))) is not None
    ]
    return {
        "mint_authority_revoked": token.get("mintAuthority") is None and bool(token),
        "freeze_authority_revoked": token.get("freezeAuthority") is None and bool(token),
        "creator": d.get("creator"),
        "creator_balance": d.get("creatorBalance"),
        "deploy_platform": d.get("deployPlatform") or d.get("launchpad"),
        "total_holders": d.get("totalHolders"),
        "top10_pct_ex_pools": round(sum(h["pct"] for h in holders[:10]), 4),
        "lp_locked_pct": max(locked) if locked else None,
        "lp_providers": d.get("totalLPProviders"),
        "market_liquidity_usd": _f(d.get("totalMarketLiquidity")),
        "insiders_detected": d.get("graphInsidersDetected"),
        "insider_networks": len(d.get("insiderNetworks") or []),
        "score_normalised": d.get("score_normalised"),
        "rugged": bool(d.get("rugged")),
        "risks": [{"name": r.get("name"), "level": r.get("level")} for r in d.get("risks") or []],
        "top_holders": holders[:20],
    }


def parse_trades(payload: Any) -> list[dict[str, Any]]:
    """
    Parse GeckoTerminal ``/pools/<pool>/trades`` (newest first, up to 300).

    Args:
        payload (Any): Decoded answer.

    Returns:
        list[dict[str, Any]]: One dict per trade: tx, block, ts, wallet, kind, usd, price_usd.
    """
    out: list[dict[str, Any]] = []
    for item in (payload or {}).get("data") or []:
        a = item.get("attributes") or {}
        if not a.get("tx_hash") or a.get("is_anomalous"):
            continue
        buy = a.get("kind") == "buy"
        out.append(
            {
                "tx": a.get("tx_hash"),
                "block": a.get("block_number"),
                "ts": a.get("block_timestamp"),
                "wallet": a.get("tx_from_address"),
                "kind": a.get("kind"),
                "usd": _f(a.get("volume_in_usd")),
                "price_usd": _f(a.get("price_to_in_usd") if buy else a.get("price_from_in_usd")),
            }
        )
    return out


class Sources:
    """The three feeds behind one rate limiter."""

    def __init__(self, limiter: RateLimiter, get: Fetcher = http_get_json) -> None:
        """
        Create the feeds.

        Args:
            limiter (RateLimiter): Shared limiter.
            get (Fetcher): JSON GET function (replaced in tests).
        """
        self.limiter = limiter
        self.get = get

    def new_pools(self) -> list[dict[str, Any]]:
        """Newest Solana pools (GeckoTerminal, page 1)."""
        self.limiter.wait("gecko")
        return parse_new_pools(self.get(f"{GECKO}/new_pools?page=1"))

    def pairs(
        self, tokens: list[str], quotes: frozenset[str] | None = None
    ) -> dict[str, dict[str, Any]]:
        """Snapshot fields for up to ``DEX_BATCH`` tokens (DexScreener)."""
        self.limiter.wait("dex")
        return parse_pairs(self.get(f"{DEXSCREENER}/{','.join(tokens[:DEX_BATCH])}"), quotes)

    def safety(self, token: str) -> dict[str, Any]:
        """RugCheck safety fields for one token."""
        self.limiter.wait("rug")
        return parse_safety(self.get(f"{RUGCHECK}/{token}/report"))

    def trades(self, pool: str) -> list[dict[str, Any]]:
        """A pool's latest trades with wallets (GeckoTerminal)."""
        self.limiter.wait("gecko")
        return parse_trades(self.get(f"{GECKO}/pools/{pool}/trades"))
