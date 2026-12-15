"""Rules-only replays for the weekly strategy audit (ADR-074). Paper only.

The audit drives ``PerpsSession``, the code the server runs, over stored candles: once an
hour, the feed answers as the exchange would have at that moment (up to 719 completed
candles and the forming one, whose price is the open of the current hour). The AI step is
left out, so every replay is the account's rules alone, and the difference between the live
account and its rules-only replay is what the AI step and live timing changed.

Candles come from Kraken's public feed, which keeps only the latest 720 candles of each
timeframe, so each audit merges what it fetched into ``data/candles/kraken/`` and later
audits can look further back. Nothing here writes a settings file or places an order.
"""

from __future__ import annotations

import bisect
import dataclasses
import json
import tempfile
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from typing import Any

from .candles import PacedFetcher
from .params import PerpsParams
from .session import CandleFetcher, PerpsSession
from .signals import make_signal

Rows = list[list[float]]
TIMEFRAMES = ("1h", "4h", "1d")
STEP = {"1h": timedelta(hours=1), "4h": timedelta(hours=4), "1d": timedelta(days=1)}
HOUR_MS = 3_600_000
# Reason: the live feed holds 720 rows, the last of them still forming.
FEED_ROWS = 719
# Minutes past each hour at which the replay runs a cycle: after any account's settle time.
CYCLE_MINUTE = 4
SETTLE_SECONDS = 180


def store_path(data_root: Path, coin: str, tf: str) -> Path:
    """Where the audit keeps one coin's completed candles of one timeframe."""
    return data_root / "candles" / "kraken" / f"{coin}-{tf}.json"


def merge_rows(old: Rows, new: Rows) -> Rows:
    """
    Merge two candle lists by open time; a row in ``new`` replaces the same time in ``old``.

    Args:
        old (Rows): Stored rows (completed candles only).
        new (Rows): Freshly fetched completed rows.

    Returns:
        Rows: Sorted by open time, one row per time.
    """
    by_time = {int(r[0]): r for r in old}
    by_time.update({int(r[0]): r for r in new})
    return [by_time[t] for t in sorted(by_time)]


def refresh_store(data_root: Path, coins: list[str], fetch: CandleFetcher) -> dict[str, int]:
    """
    Fetch the latest candles of every coin and timeframe and merge them into the store.

    Args:
        data_root (Path): Data directory.
        coins (list[str]): Coins such as ``BTC``.
        fetch (CandleFetcher): Returns ``[[ms, o, h, l, c, v], ...]``, last row forming.

    Returns:
        dict[str, int]: Stored rows per ``COIN-tf`` after the merge.
    """
    counts: dict[str, int] = {}
    for coin in coins:
        for tf in TIMEFRAMES:
            path = store_path(data_root, coin, tf)
            old = json.loads(path.read_text(encoding="utf-8")) if path.exists() else []
            fresh = fetch(f"{coin}/USD", tf)[:-1]  # Reason: the last row is still forming.
            rows = merge_rows(old, fresh)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(rows), encoding="utf-8")
            counts[f"{coin}-{tf}"] = len(rows)
    return counts


def load_store(data_root: Path, coins: list[str]) -> dict[tuple[str, str], Rows]:
    """Stored candles per ``(coin, tf)``; a missing file is an empty list."""
    out: dict[tuple[str, str], Rows] = {}
    for coin in coins:
        for tf in TIMEFRAMES:
            p = store_path(data_root, coin, tf)
            out[coin, tf] = json.loads(p.read_text(encoding="utf-8")) if p.exists() else []
    return out


class AsOfFeed:
    """A candle feed that answers as the exchange would have at ``now``."""

    def __init__(self, series: dict[tuple[str, str], Rows]) -> None:
        """
        Args:
            series (dict[tuple[str, str], Rows]): Completed candles per ``(coin, tf)``.
        """
        self.series = series
        self.opens = {k: [int(r[0]) for r in rows] for k, rows in series.items()}
        self.now = datetime.now(UTC)

    def __call__(self, symbol: str, tf: str) -> Rows:
        """Up to 719 candles completed by ``now``, then the forming one at today's price."""
        coin = symbol.split("/")[0]
        now_ms = int(self.now.timestamp() * 1000)
        step_ms = int(STEP[tf].total_seconds() * 1000)
        i = bisect.bisect_right(self.opens[coin, tf], now_ms - step_ms)
        done = self.series[coin, tf][max(0, i - FEED_ROWS) : i]
        if not done:
            return []
        # Reason: the forming candle's latest price is the open of the hour holding ``now``,
        # which is where a decision taken now would fill.
        hour = now_ms - now_ms % HOUR_MS
        hours = self.opens.get((coin, "1h"), [])
        j = bisect.bisect_left(hours, hour)
        px = self.series[coin, "1h"][j][1] if j < len(hours) and hours[j] == hour else done[-1][4]
        return [*done, [float(now_ms - now_ms % step_ms), px, px, px, px, 0.0]]

    def last_time(self, coins: list[str]) -> datetime | None:
        """The latest time every coin has a completed hourly candle for."""
        ends = [self.opens.get((c, "1h")) for c in coins]
        if not all(ends):
            return None
        last = min(e[-1] for e in ends if e)
        return datetime.fromtimestamp(last / 1000, tz=UTC) + STEP["1h"]


@dataclass
class ReplayResult:
    """One rules-only replay."""

    name: str
    start_equity_usd: Decimal
    end_equity_usd: Decimal
    max_drawdown_pct: Decimal
    events: list[dict[str, Any]] = field(default_factory=list)
    equity: list[tuple[datetime, Decimal]] = field(default_factory=list)

    def equity_at(self, when: datetime) -> Decimal:
        """Equity at the last point at or before ``when`` (the start equity before any)."""
        times = [t for t, _ in self.equity]
        i = bisect.bisect_right(times, when)
        return self.equity[i - 1][1] if i else self.start_equity_usd

    def closed(self, since: datetime | None = None) -> list[dict[str, Any]]:
        """Whole-trade closes (``CLOSED``/``LIQUIDATED``) at or after ``since``."""
        return [
            e
            for e in self.events
            if e.get("event") in ("CLOSED", "LIQUIDATED")
            and e.get("reason") != "END_OF_REPLAY"
            and (since is None or datetime.fromisoformat(e["at_utc"]) >= since)
        ]


def replay(
    name: str,
    params: PerpsParams,
    feed: AsOfFeed,
    start: datetime,
    end: datetime,
    *,
    timeframe: str,
    signal_name: str,
) -> ReplayResult:
    """
    Run the account's rules from flat, once an hour, from ``start`` to ``end``.

    Args:
        name (str): Label of this replay.
        params (PerpsParams): The settings to replay (the AI step is never used).
        feed (AsOfFeed): Stored candles.
        start (datetime): First cycle is the first hour after this.
        end (datetime): Last cycle at or before this.
        timeframe (str): ``1h`` or ``4h`` (a 1h account reads its trend from 4h candles).
        signal_name (str): The account's signal.

    Returns:
        ReplayResult: End equity, drawdown, events and the per-bar equity curve.
    """
    tmp = Path(tempfile.mkdtemp(prefix="audit-"))
    session = PerpsSession(
        dataclasses.replace(params, ai_decisions=None),
        PacedFetcher(feed, spacing_s=0.0, backoff_s=()),
        tmp / "state.json",
        tmp / "events.jsonl",
        signal=make_signal(signal_name, 6),
        signal_name=signal_name,
        timeframe=timeframe,
        trend_timeframe="4h" if timeframe == "1h" else None,
        equity_path=tmp / "equity.jsonl",
        settle_seconds=SETTLE_SECONDS,
    )
    events: list[dict[str, Any]] = []
    now = start.replace(minute=CYCLE_MINUTE, second=0, microsecond=0)
    if now <= start:
        now += STEP["1h"]
    while now <= end:
        feed.now = now
        if session.due(now):
            events += session.cycle(now)
        now += STEP["1h"]
    curve: list[tuple[datetime, Decimal]] = []
    if (tmp / "equity.jsonl").exists():
        for line in (tmp / "equity.jsonl").read_text(encoding="utf-8").splitlines():
            p = json.loads(line)
            curve.append((datetime.fromisoformat(p["at_utc"]), Decimal(p["equity_usd"])))
    meta = session.meta
    begin = Decimal(meta.get("start_equity_usd", params.starting_collateral_usd))
    return ReplayResult(
        name=name,
        start_equity_usd=begin,
        end_equity_usd=Decimal(meta.get("equity_usd", begin)),
        max_drawdown_pct=Decimal(meta.get("max_drawdown_pct", "0")),
        events=events,
        equity=curve,
    )


@dataclass(frozen=True)
class Variant:
    """One alternative to the current settings: what it changes, and the settings."""

    name: str
    change: str
    params: PerpsParams


def _scaled(x: Decimal, factor: str) -> Decimal:
    return (x * Decimal(factor)).quantize(Decimal(1), ROUND_HALF_UP)


def variants(params: PerpsParams) -> list[Variant]:
    """
    The alternatives the audit tries, each one change from the current settings.

    Every one of them changes a risk value or the coin list, so the audit can only propose
    it to the owner; it never applies one.

    Args:
        params (PerpsParams): The account's current settings.

    Returns:
        list[Variant]: Current settings first (``current``), then the alternatives.
    """
    out = [Variant("current", "the settings the bot runs now", params)]
    stop = params.stop_loss_pct_of_collateral
    if stop is not None:
        for label, factor in (("tighter", "0.75"), ("wider", "1.25")):
            new = _scaled(stop, factor)
            if new != stop and new > 0:
                out.append(
                    Variant(
                        f"stop_{label}",
                        f"stop at {new}% of collateral instead of {stop}%",
                        dataclasses.replace(params, stop_loss_pct_of_collateral=new),
                    )
                )
    if params.take_profits:
        out.append(
            Variant(
                "no_ladder",
                "no take-profit ladder (hold until the stop or the signal closes)",
                dataclasses.replace(params, take_profits=None),
            )
        )
    if len(params.markets) > 2:
        for coin in params.markets:
            rest = {m: mint for m, mint in params.markets.items() if m != coin}
            out.append(
                Variant(
                    f"drop_{coin}",
                    f"trade without {coin}",
                    dataclasses.replace(params, markets=rest),
                )
            )
    return out
