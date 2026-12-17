"""Rug sprint study (ADR-081): would quick in-and-out trades on risky coins pay? SHADOW ONLY.

The owner asked (2026-12-17) whether coins that look like rugs can still be traded if the trade
is quick: get in early, take 2x-3x, get out. Moonbot skips those coins (they fail a safety
gate), so this module measures the idea without trading it. It moves no money, changes no
Moonbot decision and holds no risk value: the variant grid below is a measuring stick, and
the owner picks real values (if any) from its results.

Each coin Moonbot skips for a safety reason, while its market score qualifies, becomes one
candidate. At the next snapshot every variant "buys" a fixed $100 at that snapshot's price,
with the same price impact and costs as Moonbot. A variant then exits at its take-profit, its
stop (filled at the snapshot price, so gaps hurt), its time limit, or a rug (written off at
zero, because a pulled pool cannot be sold into). Snapshots are about one a minute for a
coin's first two hours, so exits are checked at that pace too.

It also keeps a rug profile: for every coin that rugged, how far it rose from its first price
before the rug (from the first price the recorder saw) and how many minutes after the pool
opened the peak and the rug came.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from statistics import median
from typing import Any

# Moonbot skip reasons that mean "looks like a rug" rather than "busy" or "too late".
SPRINT_REASONS = frozenset(
    {
        "no_safety_report",
        "scam_tie",
        "mint_authority",
        "freeze_authority",
        "holder_concentration",
        "lp_unlocked",
        "insiders",
    }
)
SHADOW_USD = 100.0


@dataclass(frozen=True)
class Variant:
    """One way to run the quick trade. A measuring stick, not a setting."""

    name: str
    ladder: tuple[tuple[float, float], ...]  # (price multiple, % of the buy to sell there)
    stop_pct: float
    max_min: float


def _grid() -> tuple[Variant, ...]:
    ladders: dict[str, tuple[tuple[float, float], ...]] = {
        "1.5x": ((1.5, 100.0),),
        "2x": ((2.0, 100.0),),
        "3x": ((3.0, 100.0),),
        "2x+3x": ((2.0, 50.0), (3.0, 50.0)),
    }
    return tuple(
        Variant(f"tp{lname}_stop{stop}_max{mins}m", ladder, float(stop), float(mins))
        for lname, ladder in ladders.items()
        for stop in (20, 35)
        for mins in (15, 30, 60)
    )


VARIANTS = _grid()
Fill = Callable[[float, float, float, bool], float]


def _ts(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


@dataclass
class _Shadow:
    variant: Variant
    opened: str
    entry: float  # paid price, after impact and the swap fee
    tokens: float
    step: int = 0
    got_usd: float = 0.0
    end: str | None = None
    held_min: float = 0.0


@dataclass
class _Rise:
    created: str | None
    first: float
    peak: float
    peak_ts: str


@dataclass
class SprintStudy:
    """Shadow trades on coins skipped for safety reasons, plus the rug profile."""

    fill: Fill
    network_fee_usd: float
    pending: dict[str, str] = field(default_factory=dict)  # pool -> skip reason
    reasons: dict[str, str] = field(default_factory=dict)  # pool -> reason it entered on
    open: dict[str, list[_Shadow]] = field(default_factory=dict)
    done: list[_Shadow] = field(default_factory=list)
    rises: dict[str, _Rise] = field(default_factory=dict)
    rugs: list[dict[str, float]] = field(default_factory=list)
    rugged: set[str] = field(default_factory=set)

    def candidate(self, pool: str, reason: str) -> None:
        """Note a coin Moonbot skipped; it is bought (in shadow) on its next snapshot."""
        if reason in SPRINT_REASONS and pool not in self.reasons and pool not in self.pending:
            self.pending[pool] = reason

    def on_snapshot(
        self,
        pool: str,
        created: str | None,
        price: float | None,
        liquidity: float | None,
        rug: bool,
        now: str,
    ) -> None:
        """Advance the shadow trades and the rise of one coin on a snapshot."""
        if pool in self.rugged:
            return
        if price and not rug:
            self._track_rise(pool, created, price, now)
        if rug:
            self._on_rug(pool, created, now)
            return
        if not price:
            return
        if (reason := self.pending.pop(pool, None)) is not None:
            self._open(pool, reason, price, liquidity or 0.0, now)
            return
        for s in list(self.open.get(pool, [])):
            self._advance(pool, s, price, liquidity or 0.0, now)

    def _track_rise(self, pool: str, created: str | None, price: float, now: str) -> None:
        r = self.rises.get(pool)
        if r is None:
            self.rises[pool] = _Rise(created, price, price, now)
        elif price > r.peak:
            r.peak, r.peak_ts = price, now

    def forget(self, pool: str) -> None:
        """Drop a coin the recorder stopped following (its shadow trades end on time)."""
        self.pending.pop(pool, None)
        self.rises.pop(pool, None)

    def _on_rug(self, pool: str, created: str | None, now: str) -> None:
        self.rugged.add(pool)
        self.pending.pop(pool, None)
        for s in self.open.pop(pool, []):
            self._finish(s, "rug", now)
        r = self.rises.pop(pool, None)
        if r is not None:
            start = _ts(r.created) if r.created else None
            self.rugs.append(
                {
                    "peak_x": r.peak / r.first,
                    "min_to_peak": (_ts(r.peak_ts) - start).total_seconds() / 60 if start else -1,
                    "min_to_rug": (_ts(now) - start).total_seconds() / 60 if start else -1,
                }
            )

    def _open(self, pool: str, reason: str, price: float, liquidity: float, now: str) -> None:
        self.reasons[pool] = reason
        paid = self.fill(price, SHADOW_USD, liquidity, True)
        self.open[pool] = [_Shadow(v, now, paid, SHADOW_USD / paid) for v in VARIANTS]

    def _sell(self, s: _Shadow, tokens: float, price: float, liquidity: float) -> None:
        tokens = min(tokens, s.tokens)
        got = tokens * self.fill(price, tokens * price, liquidity, False)
        s.got_usd += max(got - self.network_fee_usd, 0.0)
        s.tokens -= tokens

    def _advance(self, pool: str, s: _Shadow, price: float, liquidity: float, now: str) -> None:
        v = s.variant
        if price <= s.entry * (1 - v.stop_pct / 100):
            self._sell(s, s.tokens, price, liquidity)
            return self._close(pool, s, "stop", now)
        start_tokens = SHADOW_USD / s.entry
        while s.step < len(v.ladder) and price >= s.entry * v.ladder[s.step][0]:
            # Reason: a resting sell at the target fills at the target. Selling at the snapshot
            # price let a few bad prices (a coin "up" 10,000x for one snapshot) swamp the
            # averages: the first results (2026-12-17) averaged +500,000% on a 40% win rate.
            target = s.entry * v.ladder[s.step][0]
            self._sell(s, start_tokens * v.ladder[s.step][1] / 100, target, liquidity)
            s.step += 1
        if s.tokens <= 1e-12:
            return self._close(pool, s, "take_profit", now)
        if (_ts(now) - _ts(s.opened)).total_seconds() / 60 >= v.max_min:
            self._sell(s, s.tokens, price, liquidity)
            return self._close(pool, s, "time", now)
        return None

    def _close(self, pool: str, s: _Shadow, end: str, now: str) -> None:
        self.open[pool].remove(s)
        if not self.open[pool]:
            del self.open[pool]
        self._finish(s, end, now)

    def _finish(self, s: _Shadow, end: str, now: str) -> None:
        if end == "rug":
            s.tokens = 0.0  # Reason: no liquidity left, nothing can be sold
        s.end = end
        s.held_min = (_ts(now) - _ts(s.opened)).total_seconds() / 60
        self.done.append(s)

    def summary(self) -> dict[str, Any]:
        """Results per variant (best first) and the rug profile, for the Moonbot summary."""
        rows: list[dict[str, Any]] = []
        for v in VARIANTS:
            mine = [s for s in self.done if s.variant is v]
            if not mine:
                continue
            # Reason: each shadow buy costs $100 plus the network fee on the way in.
            pnl = [s.got_usd - SHADOW_USD - self.network_fee_usd for s in mine]
            ends: dict[str, int] = {}
            for s in mine:
                ends[s.end or "?"] = ends.get(s.end or "?", 0) + 1
            rows.append(
                {
                    "variant": v.name,
                    "trades": len(mine),
                    "win_rate": round(sum(p > 0 for p in pnl) / len(mine), 3),
                    "avg_return_pct": round(sum(pnl) / len(mine) / SHADOW_USD * 100, 2),
                    "median_return_pct": round(median(pnl) / SHADOW_USD * 100, 2),
                    "net_usd_per_100": round(sum(pnl), 2),
                    "median_min_held": round(median(s.held_min for s in mine), 1),
                    "ends": dict(sorted(ends.items())),
                }
            )
        rows.sort(key=lambda r: r["avg_return_pct"], reverse=True)
        by_reason: dict[str, int] = {}
        for reason in self.reasons.values():
            by_reason[reason] = by_reason.get(reason, 0) + 1
        return {
            "candidates": len(self.reasons),
            "candidates_by_reason": dict(sorted(by_reason.items())),
            "open": sum(len(v) for v in self.open.values()) // max(len(VARIANTS), 1),
            "variants": rows,
            "rug_profile": _rug_profile(self.rugs),
        }


def _rug_profile(rugs: list[dict[str, float]]) -> dict[str, Any]:
    if not rugs:
        return {"rugs": 0}
    timed = [r for r in rugs if r["min_to_rug"] >= 0]
    return {
        "rugs": len(rugs),
        "median_peak_x": round(median(r["peak_x"] for r in rugs), 2),
        "reached_1_5x_pct": round(sum(r["peak_x"] >= 1.5 for r in rugs) / len(rugs) * 100, 1),
        "reached_2x_pct": round(sum(r["peak_x"] >= 2 for r in rugs) / len(rugs) * 100, 1),
        "reached_3x_pct": round(sum(r["peak_x"] >= 3 for r in rugs) / len(rugs) * 100, 1),
        "median_min_to_peak": round(median(r["min_to_peak"] for r in timed), 1) if timed else None,
        "median_min_to_rug": round(median(r["min_to_rug"] for r in timed), 1) if timed else None,
    }
