"""Market intel for the AI panel (ADR-073). Paper only, advisory only.

Two layers, both free:

1. **Numbers** the server fetches itself from Hyperliquid's public info API (no key, read-only
   POST): mark price, 24h change, 24h volume vs its 7-day average, funding, open interest and
   its 24h change, and order-book depth within 2% of mid. Hyperliquid lists every coin the
   bots trade (BTC ETH SOL XRP ZEC HYPE) and is the deepest perps venue reachable without a
   key. A coin that fails is marked ``unknown``; nothing is guessed.
2. **Claude's analyst report**: a scheduled Claude task reads these numbers from the ops repo,
   adds current news and sentiment from the web, and writes ``intel/latest.json`` there. The
   status push copies it to ``data/intel/claude-latest.json``; it is used while under
   ``CLAUDE_MAX_AGE`` old.

The snapshot is written to ``data/state/market-intel.json`` (pushed to the ops repo hourly)
and one line per refresh to ``data/logs/market-intel.jsonl`` (kept ``HISTORY_DAYS``).

Nothing here can place, size or change a trade. The panel sees it as context; every call the
models make still passes the same code checks (``ai_decisions.apply``), which only allow calls
that lower or keep risk.
"""

from __future__ import annotations

import json
import os
import threading
import time
import urllib.request
from collections.abc import Callable, Iterable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

HL_INFO = "https://api.hyperliquid.xyz/info"
TIMEOUT_S = 15
DEPTH_BAND = 0.02  # +-2% of mid
WALL_SIG_FIGS = 3  # coarser book for liquidity walls
WALL_BAND = 0.08  # walls within +-8% of mid
WALLS_PER_SIDE = 3
HISTORY_DAYS = 8
INTEL_MAX_AGE = timedelta(hours=3)
CLAUDE_MAX_AGE = timedelta(hours=8)
# Reason: the Claude report is free text from a model; keep only known fields, cut to size,
# so a malformed or oversized file cannot crowd the panel's prompt.
CLAUDE_TEXT_MAX = 300
CLAUDE_LIST_MAX = 8

Post = Callable[[dict[str, Any]], Any]


def _post(body: dict[str, Any]) -> Any:
    req = urllib.request.Request(
        HL_INFO,
        data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json", "User-Agent": "paper-trader-research/1.0"},
    )
    with urllib.request.urlopen(req, timeout=TIMEOUT_S) as resp:  # noqa: S310 (fixed https)
        return json.loads(resp.read())


def _f(value: Any) -> float | None:
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    return out if out == out else None  # NaN -> None


def _r(value: float | None, digits: int = 2) -> float | None:
    return None if value is None else round(value, digits)


def _asset_contexts(post: Post) -> dict[str, dict[str, Any]]:
    """Coin -> Hyperliquid asset context (funding, open interest, volume, prices)."""
    meta, ctxs = post({"type": "metaAndAssetCtxs"})
    names = [u.get("name") for u in meta.get("universe", [])]
    return {n: c for n, c in zip(names, ctxs, strict=False) if isinstance(n, str)}


def _avg_daily_volume_usd(post: Post, coin: str, now: datetime) -> float | None:
    """Average daily notional volume over the 7 full UTC days before today."""
    end = int(now.timestamp() * 1000)
    start = int((now - timedelta(days=8)).timestamp() * 1000)
    req = {"coin": coin, "interval": "1d", "startTime": start, "endTime": end}
    candles = post({"type": "candleSnapshot", "req": req})
    today = now.astimezone(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
    full = [c for c in candles if int(c.get("t", 0)) < int(today.timestamp() * 1000)]
    vols = [(_f(c.get("v")) or 0.0) * (_f(c.get("c")) or 0.0) for c in full[-7:]]
    return sum(vols) / len(vols) if vols else None


def _depth(post: Post, coin: str) -> dict[str, float | None]:
    """USD resting within +-2% of mid, bid/ask imbalance and spread (basis points)."""
    book = post({"type": "l2Book", "coin": coin, "nSigFigs": 4})
    bids, asks = book["levels"][0], book["levels"][1]
    best_bid, best_ask = float(bids[0]["px"]), float(asks[0]["px"])
    mid = (best_bid + best_ask) / 2
    bid_usd = sum(
        float(b["px"]) * float(b["sz"]) for b in bids if float(b["px"]) >= mid * (1 - DEPTH_BAND)
    )
    ask_usd = sum(
        float(a["px"]) * float(a["sz"]) for a in asks if float(a["px"]) <= mid * (1 + DEPTH_BAND)
    )
    total = bid_usd + ask_usd
    return {
        "depth_2pct_bid_usd": _r(bid_usd, 0),
        "depth_2pct_ask_usd": _r(ask_usd, 0),
        # +1 all bids, -1 all asks; aggregated book levels, so a rough read
        "book_imbalance": _r((bid_usd - ask_usd) / total, 3) if total else None,
        "spread_bps": _r((best_ask - best_bid) / mid * 1e4, 2),
    }


def _walls(post: Post, coin: str) -> list[dict[str, Any]]:
    """
    The biggest resting bid and ask clusters (a one-hour liquidity heatmap slice, ADR-083).

    A coarser book (3 significant figures) groups orders into wider price buckets, so the 20
    levels a side reach further from the price than the 2% depth figure above.
    """
    book = post({"type": "l2Book", "coin": coin, "nSigFigs": WALL_SIG_FIGS})
    bids, asks = book["levels"][0], book["levels"][1]
    mid = (float(bids[0]["px"]) + float(asks[0]["px"])) / 2
    out: list[dict[str, Any]] = []
    for side, levels in (("bid", bids), ("ask", asks)):
        rows = [(float(x["px"]), float(x["px"]) * float(x["sz"])) for x in levels]
        rows = [r for r in rows if abs(r[0] / mid - 1) <= WALL_BAND]
        total = sum(u for _, u in rows)
        for px, usd in sorted(rows, key=lambda r: -r[1])[:WALLS_PER_SIDE]:
            out.append(
                {
                    "side": side,
                    "price": px,
                    "usd": _r(usd, 0),
                    "share_of_side": _r(usd / total, 2) if total else None,
                    "dist_pct": _r((px / mid - 1) * 100, 3),
                }
            )
    return out


def _oi_24h_ago(history: list[dict[str, Any]], coin: str, now: datetime) -> float | None:
    """Open interest (USD) from the logged snapshot closest to 24h ago (within 3h)."""
    target = now - timedelta(hours=24)
    best: tuple[timedelta, float] | None = None
    for row in history:
        try:
            when = datetime.fromisoformat(str(row["as_of_utc"]))
        except (KeyError, ValueError):
            continue
        oi = _f(row.get("coins", {}).get(coin, {}).get("open_interest_usd"))
        gap = abs(when - target)
        if oi is not None and gap <= timedelta(hours=3) and (best is None or gap < best[0]):
            best = (gap, oi)
    return None if best is None else best[1]


def coin_numbers(
    post: Post, coin: str, ctx: dict[str, Any] | None, history: list[dict[str, Any]], now: datetime
) -> dict[str, Any]:
    """
    One coin's numbers; any part that fails is left ``None`` with the reason in ``errors``.

    Args:
        post (Post): Info API client.
        coin (str): Coin name as Hyperliquid lists it.
        ctx (dict | None): Its asset context, or None when Hyperliquid did not list it.
        history (list): Earlier snapshots (for the open-interest change).
        now (datetime): Current time (UTC).

    Returns:
        dict[str, Any]: The coin's figures.
    """
    out: dict[str, Any] = {"errors": []}
    if ctx is None:
        out["errors"].append("not listed on Hyperliquid")
        return out
    mark, prev = _f(ctx.get("markPx")), _f(ctx.get("prevDayPx"))
    vol, oi_coins = _f(ctx.get("dayNtlVlm")), _f(ctx.get("openInterest"))
    funding = _f(ctx.get("funding"))
    oi_usd = oi_coins * mark if oi_coins is not None and mark is not None else None
    out.update(
        {
            "mark": mark,
            "change_24h_pct": _r((mark / prev - 1) * 100) if mark and prev else None,
            "volume_24h_usd": _r(vol, 0),
            # Hyperliquid funding is charged hourly; positive means longs pay shorts.
            "funding_1h_pct": _r(funding * 100, 5) if funding is not None else None,
            "funding_annual_pct": _r(funding * 100 * 24 * 365, 1) if funding is not None else None,
            "open_interest_usd": _r(oi_usd, 0),
        }
    )
    old_oi = _oi_24h_ago(history, coin, now)
    out["oi_change_24h_pct"] = _r((oi_usd / old_oi - 1) * 100) if oi_usd and old_oi else None
    out["crowding"] = crowding(out["funding_annual_pct"], out["oi_change_24h_pct"])
    try:
        avg = _avg_daily_volume_usd(post, coin, now)
        out["volume_vs_7d_avg"] = _r(vol / avg, 2) if vol is not None and avg else None
    except Exception as exc:  # noqa: BLE001 - one figure failing is not fatal
        out["volume_vs_7d_avg"] = None
        out["errors"].append(f"candles: {type(exc).__name__}")
    try:
        out.update(_depth(post, coin))
    except Exception as exc:  # noqa: BLE001
        out["errors"].append(f"book: {type(exc).__name__}")
    try:
        out["liquidity_walls"] = _walls(post, coin)
    except Exception as exc:  # noqa: BLE001
        out["errors"].append(f"walls: {type(exc).__name__}")
    return out


def crowding(funding_annual_pct: float | None, oi_change_24h_pct: float | None) -> str:
    """
    A plain squeeze hint: which side is paying to stay in while open interest grows.

    Args:
        funding_annual_pct (float | None): Annualised funding (positive: longs pay).
        oi_change_24h_pct (float | None): Open interest change over 24h.

    Returns:
        str: ``crowded_short`` (bounce/short-squeeze risk), ``crowded_long`` (flush risk),
        ``balanced`` or ``unknown``.
    """
    if funding_annual_pct is None:
        return "unknown"
    # Reason: thresholds are descriptive labels for the models, not trade rules. About -10%/yr
    # means shorts pay noticeably; +30%/yr is well above the usual ~11% long premium.
    growing = oi_change_24h_pct is None or oi_change_24h_pct > 0
    if funding_annual_pct <= -10 and growing:
        return "crowded_short"
    if funding_annual_pct >= 30 and growing:
        return "crowded_long"
    return "balanced"


def read_history(path: Path) -> list[dict[str, Any]]:
    """Logged snapshots (bad lines skipped)."""
    if not path.exists():
        return []
    rows = []
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            rows.append(json.loads(line))
        except ValueError:
            continue
    return rows


def _trim_text(value: Any, limit: int = CLAUDE_TEXT_MAX) -> str:
    return str(value)[:limit]


def read_claude_report(path: Path, now: datetime) -> dict[str, Any] | None:
    """
    The Claude analyst's latest report, reduced to known fields, or None when absent or stale.

    Args:
        path (Path): ``data/intel/claude-latest.json``.
        now (datetime): Current time (UTC).

    Returns:
        dict | None: ``as_of_utc``, ``regime`` (trending_up, trending_down, choppy or
        squeezing), ``bounce_risk`` (level and reason, for a book that is mostly short),
        ``coins`` (bias, confidence, reason), ``calendar`` (events in the next 48h),
        ``takeaways``, ``events`` and ``memes``.
    """
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        as_of = datetime.fromisoformat(str(raw["as_of_utc"]).replace("Z", "+00:00"))
    except (OSError, ValueError, KeyError, TypeError):
        return None
    if as_of.tzinfo is None or now - as_of > CLAUDE_MAX_AGE:
        return None
    coins = {}
    for coin, row in list((raw.get("coins") or {}).items())[:12]:
        if isinstance(row, dict):
            coins[_trim_text(coin, 12)] = {
                "bias": _trim_text(row.get("bias", "unknown"), 12),
                "confidence": _trim_text(row.get("confidence", "unknown"), 8),
                "reason": _trim_text(row.get("reason", "")),
            }

    def _list(key: str) -> list[str]:
        items = raw.get(key) or []
        return [_trim_text(i) for i in items[:CLAUDE_LIST_MAX]] if isinstance(items, list) else []

    memes = raw.get("memes") or []
    bounce = raw.get("bounce_risk") if isinstance(raw.get("bounce_risk"), dict) else {}
    calendar = []
    raw_cal = raw.get("calendar")
    for ev in raw_cal if isinstance(raw_cal, list) else []:
        if not isinstance(ev, dict):
            continue
        try:
            when = datetime.fromisoformat(str(ev["when_utc"]).replace("Z", "+00:00"))
        except (KeyError, ValueError):
            continue
        # Reason: only what is still ahead (or just started) and within two days matters.
        if when.tzinfo is not None and now - timedelta(hours=2) <= when <= now + timedelta(
            hours=48
        ):
            calendar.append(
                {
                    "when_utc": when.isoformat(),
                    "event": _trim_text(ev.get("event", "")),
                    "coins": _trim_text(ev.get("coins", "all"), 60),
                    "impact": _trim_text(ev.get("impact", "unknown"), 8),
                }
            )
    return {
        "as_of_utc": as_of.isoformat(),
        "regime": _trim_text(raw.get("regime", "unknown"), 24),
        "bounce_risk": {
            "level": _trim_text(bounce.get("level", "unknown"), 8),
            "reason": _trim_text(bounce.get("reason", "")),
        },
        "calendar": calendar[:CLAUDE_LIST_MAX],
        "coins": coins,
        "takeaways": _list("takeaways"),
        "events": _list("events"),
        "memes": [
            {k: _trim_text(m.get(k, "")) for k in ("symbol", "note", "red_flags")}
            for m in (memes if isinstance(memes, list) else [])[:5]
            if isinstance(m, dict)
        ],
    }


def collect(
    root: Path,
    coins: Iterable[str],
    news: Callable[[], dict[str, Any]] | None = None,
    post: Post = _post,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> dict[str, Any]:
    """
    Fetch a fresh snapshot, save it, and log it. Never raises for a source that fails.

    Args:
        root (Path): Data root (``data/``).
        coins (Iterable[str]): Coins to cover.
        news (Callable | None): Headline and Fear & Greed source (``ai_news.fetch_news``).
        post (Post): Hyperliquid info client.
        clock (Callable): Wall clock (tests).

    Returns:
        dict[str, Any]: The snapshot, as written to ``state/market-intel.json``.
    """
    now = clock().astimezone(UTC)
    log = root / "logs" / "market-intel.jsonl"
    history = read_history(log)
    snap: dict[str, Any] = {
        "as_of_utc": now.isoformat(),
        "source": "hyperliquid public info API",
        "coins": {},
        "errors": [],
    }
    try:
        ctxs: dict[str, dict[str, Any]] | None = _asset_contexts(post)
    except Exception as exc:  # noqa: BLE001 - venue down: every coin unknown
        ctxs = None
        snap["errors"].append(f"asset contexts: {type(exc).__name__}")
    for coin in coins:
        if ctxs is None:
            snap["coins"][coin] = {"errors": ["venue unavailable"]}
            continue
        snap["coins"][coin] = coin_numbers(post, coin, ctxs.get(coin), history, now)
        time.sleep(0.05)  # Reason: be gentle with a free public API
    if news is not None:
        try:
            snap["news"] = news()
        except Exception as exc:  # noqa: BLE001
            snap["errors"].append(f"news: {type(exc).__name__}")
    claude = read_claude_report(root / "intel" / "claude-latest.json", now)
    if claude is not None:
        snap["claude_analyst"] = claude
    _write(root / "state" / "market-intel.json", snap)
    _append_history(log, history, snap, now)
    return snap


def _tmp_for(path: Path) -> Path:
    # Reason: two services can write at once (hourly refresh, macro refresh); a fixed temp
    # name would let one replace() the other's file away.
    return path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")


def _write(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = _tmp_for(path)
    tmp.write_text(json.dumps(data, sort_keys=True, indent=1), encoding="utf-8")
    tmp.replace(path)


def _append_history(
    path: Path, history: list[dict[str, Any]], snap: dict[str, Any], now: datetime
) -> None:
    cutoff = now - timedelta(days=HISTORY_DAYS)
    keep = []
    for row in history:
        try:
            if datetime.fromisoformat(str(row["as_of_utc"])) >= cutoff:
                keep.append(row)
        except (KeyError, ValueError):
            continue
    slim = {"as_of_utc": snap["as_of_utc"], "coins": snap["coins"]}
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = _tmp_for(path)
    tmp.write_text(
        "".join(json.dumps(r, sort_keys=True) + "\n" for r in [*keep, slim]), encoding="utf-8"
    )
    tmp.replace(path)


PANEL_FIELDS = (
    "change_24h_pct",
    "volume_vs_7d_avg",
    "funding_annual_pct",
    "oi_change_24h_pct",
    "depth_2pct_bid_usd",
    "depth_2pct_ask_usd",
    "book_imbalance",
    "crowding",
)


def for_panel(root: Path, now: datetime) -> dict[str, Any] | None:
    """
    The compact intel the panel sees with every decision, or None when there is none fresh.

    Reads the saved snapshot (no network). Numbers older than ``INTEL_MAX_AGE`` are dropped;
    the Claude report is re-read so a new one is used as soon as it lands.

    Args:
        root (Path): Data root.
        now (datetime): Current time (UTC).

    Returns:
        dict | None: ``market`` (per coin figures), ``claude_analyst`` and ``note``.
    """
    out: dict[str, Any] = {}
    try:
        snap = json.loads((root / "state" / "market-intel.json").read_text(encoding="utf-8"))
        as_of = datetime.fromisoformat(str(snap["as_of_utc"]))
        if now - as_of <= INTEL_MAX_AGE:
            out["market_as_of_utc"] = snap["as_of_utc"]
            out["market"] = {
                c: {k: v.get(k) for k in PANEL_FIELDS} for c, v in snap.get("coins", {}).items()
            }
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        pass
    claude = read_claude_report(root / "intel" / "claude-latest.json", now)
    if claude is not None:
        out["claude_analyst"] = claude
    if not out:
        return None
    out["note"] = (
        "Advisory context only. It never justifies a larger position, a wider stop or "
        "removing a stop; use it to judge whether the rules' trend still has support. "
        "crowded_short or a high bounce_risk argues for banking profit on shorts; a high-impact "
        "calendar event within 24h argues for skipping new entries until it has passed."
    )
    return out


def panel_sources(
    root: Path,
    coins: list[str],
    fetch_news: Callable[[], dict[str, Any]],
    post: Post = _post,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> tuple[Callable[[], dict[str, Any]], Callable[[datetime], dict[str, Any] | None]]:
    """
    The panel's macro-analyst facts source and its per-decision intel reader.

    Args:
        root (Path): Data root.
        coins (list[str]): Coins to cover.
        fetch_news (Callable): Headline and Fear & Greed source.
        post (Post): Hyperliquid info client (tests).
        clock (Callable): Wall clock (tests).

    Returns:
        tuple: ``news()`` (fresh snapshot plus headlines, saved on the way) and ``intel(now)``.
    """

    def news() -> dict[str, Any]:
        snap = collect(root, coins, fetch_news, post, clock)
        facts: dict[str, Any] = {**snap.get("news", {}), "coins": snap["coins"]}
        if "claude_analyst" in snap:
            facts["claude_analyst"] = snap["claude_analyst"]
        return facts

    return news, lambda now: for_panel(root, now)
