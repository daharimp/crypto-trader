"""Wallet watch (ADR-081): who is selling a coin Moonbot holds. LOGGING ONLY.

The recorder reads a held coin's latest trades every couple of minutes (``watch_trades_every_s``
in ``configs/meme/recorder.yaml``). When the coin's creator, or a wallet in the scam book
(creators, insiders and early dumpers of coins that rugged, ADR-071), sells, Moonbot journals a
``WALLET_ALERT``. It does not act on it: an exit on these alerts would be a new rule, and its
threshold is the owner's call.
"""

from __future__ import annotations

from typing import Any


def wallet_alert(
    pool: str,
    token: str,
    trades: list[dict[str, Any]],
    creator: str | None,
    scam_reasons: dict[str, set[str]],
    now: str,
) -> dict[str, Any] | None:
    """
    A ``WALLET_ALERT`` row when the creator or a flagged wallet sold, else None.

    Args:
        pool (str): Pool address.
        token (str): Token address.
        trades (list[dict[str, Any]]): New trades read for the pool.
        creator (str | None): The coin's creator wallet from its safety report.
        scam_reasons (dict[str, set[str]]): Scam book wallets and why each was flagged.
        now (str): Event time.

    Returns:
        dict[str, Any] | None: The journal row, or None when nobody of note sold.
    """
    sellers: dict[str, dict[str, Any]] = {}
    for t in trades:
        wallet = t.get("wallet")
        if t.get("kind") != "sell" or not wallet:
            continue
        why = sorted(
            scam_reasons.get(wallet, set()) | ({"creator"} if wallet == creator else set())
        )
        if not why:
            continue
        row = sellers.setdefault(wallet, {"wallet": wallet, "why": why, "usd": 0.0})
        row["usd"] = round(row["usd"] + float(t.get("usd") or 0.0), 2)
    if not sellers:
        return None
    return {
        "type": "WALLET_ALERT",
        "ts": now,
        "pool": pool,
        "token": token,
        "sold_usd": round(sum(s["usd"] for s in sellers.values()), 2),
        "sellers": list(sellers.values()),
    }
