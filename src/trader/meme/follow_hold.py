"""Hold study (ADR-099): would the follow lane do better holding a coin it sells? SHADOW ONLY.

The owner's idea (2026-12-28): a coin that goes quiet may be one whose top holders wait out the
early sellers ("jeets"), so selling it could miss the run after. This module measures that and
trades nothing: it moves no money, changes no lane decision and holds no risk value. The variants
are a measuring stick; the owner picks real values (if any) from the results.

Every time the lane sells on its time limit or because a followed wallet sold, the coin is held on
in shadow and the result is compared with the sale the lane made. Rugs, stops and coins without a
price never enter: those are pulled or dead pools, not quiet ones. Each sale is labelled by what
the coin was doing just before it: ``flat_steady``, ``flat_draining``, ``moving``, or ``unclear``
(fewer than 5 minutes of prices without gaps).

A shadow hold keeps the lane's own stop, take-profits and rug exit. ``guard`` variants also sell
once the coin stops being quiet (price or pool 20% below its level at the sale). A coin that loses
its price while the watch is asking for it is ``dead`` and worth zero. A hold is scored only when
its prices were due to last to its end, whatever happened to the coin; otherwise survivors would
drop out and rugs stay in. ``not_due`` counts the others, ``lost`` those whose prices stopped
anyway.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from statistics import median
from typing import Any

from trader.meme.follow import FollowLane
from trader.meme.follow_unpriced import UnpricedClock

LIMIT_REASONS = frozenset({"time_stop", "hold_price", "hold_pool"})  # the last two: ADR-100
REASONS = LIMIT_REASONS | {"wallet_sold"}
SHADOW_USD = 200.0
WINDOW_S = 600.0  # what the coin did in the last 10 minutes before the sale
MIN_SEEN_S = 300.0  # fewer seconds of prices than this: too little to call flat
MAX_SILENCE_S = 120.0  # the same for a longer gap between two prices
FLAT_SPREAD = 0.20  # highest price at most 20% above the lowest
STEADY_POOL = 0.80  # pool at least 80% of its highest level in the window
POOL_LEFT = 0.50  # and at least half of its highest level since the buy
HOLDERS_KEPT = 0.90  # the first top 10 still hold at least 90% of what they held
GRACE_S = 300.0  # a price this late no longer stands for the variant's end
DEAD_MIN = 30.0
CHECKPOINTS = (1, 2, 3, 5, 10, 15, 20, 25, 30, 45, 60, 90, 120)  # minutes after the sale


@dataclass(frozen=True)
class Variant:
    """One way to hold on. A measuring stick, not a setting."""

    name: str
    max_min: float
    guard: bool


VARIANTS = tuple(
    Variant(f"{'guard' if guard else 'hold'}_{mins}m", float(mins), guard)
    for guard in (False, True)
    for mins in (15, 25, 60, 120)
)
MAX_HOLD_S = max(v.max_min for v in VARIANTS) * 60


def _s(value: str) -> float:
    return datetime.fromisoformat(value).timestamp()


def holders_kept(before: list[dict[str, Any]], after: list[dict[str, Any]]) -> float | None:
    """
    Share of the first snapshot's top-10 holdings those wallets still have in the second.

    A wallet missing from the second list counts as sold. Returns None when a list is empty, or
    when both are identical: that is most likely a cached report, which says nothing.
    """
    if not before or not after or before == after:
        return None
    now = {h["owner"]: float(h["pct"]) for h in after}
    top = before[:10]
    held = sum(float(h["pct"]) for h in top)
    return sum(now.get(h["owner"], 0.0) for h in top) / held if held > 0 else None


@dataclass
class _Shadow:
    variant: Variant
    tokens: float
    step: int
    got_usd: float = 0.0
    end: str | None = None
    held_min: float = 0.0


@dataclass
class _Sale:
    """A coin the lane just sold, held on in shadow."""

    mint: str
    row: dict[str, Any]
    at: float
    price: float
    liquidity: float
    peak: float
    entry: float
    stop: float
    tokens_at_open: float
    base_usd: float
    covered_s: float  # how long prices were due to last, known at the sale
    shadows: list[_Shadow]
    tracked: bool = False
    pulled: bool = False
    sold_at: float | None = None  # a followed wallet sold after a time-limit sale
    last_price: float = 0.0
    path: dict[str, list[float]] = field(default_factory=dict)


@dataclass
class HoldStudy:
    """Shadow holds of the coins the lane sells. Feed it every watch event after the lane."""

    lane: FollowLane
    price_for_min: float  # how long the watch prices a coin after its last followed buy
    rows: list[dict[str, Any]] = field(default_factory=list)
    live: dict[str, _Sale] = field(default_factory=dict)
    opened: dict[str, dict[str, Any]] = field(default_factory=dict)
    peaks: dict[str, float] = field(default_factory=dict)  # highest pool since the buy
    window: dict[str, deque[tuple[float, float, float]]] = field(default_factory=dict)
    now: float = 0.0
    last_buy: dict[str, float] = field(default_factory=dict)
    holders: dict[str, dict[str, list[dict[str, Any]]]] = field(default_factory=dict)

    def __post_init__(self) -> None:
        """Count silence only for coins the watch keeps asking about."""
        self.clock = UnpricedClock(DEAD_MIN)
        self._summary: tuple[int, dict[str, Any]] | None = None

    @property
    def _fill(self) -> Callable[[float, float, float, bool], float]:
        return self.lane._fill  # noqa: SLF001 (same package: the study must cost what the lane does)

    def on_event(self, e: dict[str, Any], lane_rows: list[dict[str, Any]]) -> None:
        """
        Apply one watch event.

        Args:
            e (dict[str, Any]): The event, already applied to the lane.
            lane_rows (list[dict[str, Any]]): What the lane did on it.
        """
        mint, ts, kind = e.get("mint"), e.get("ts"), e.get("type")
        if not mint or not ts:
            return
        now = self.now = _s(ts)
        if kind == "WALLET_TRADE":
            self._on_trade(mint, e, now)
        elif kind == "HOLD_WATCH":
            sale = self.live.get(mint)
            if sale is not None and now - sale.at <= GRACE_S:
                sale.tracked = True
        elif kind == "HOLDERS":
            start = self.live[mint].at if mint in self.live else self._bought_at(mint)
            # Reason: a read delayed by a restart shows a later moment, not the buy or the sale.
            fits = e.get("when") == ("sale" if mint in self.live else "open")
            if fits and start is not None and now - start <= GRACE_S:
                # Reason: a restarted watch reads its coins again; the first one is at the buy.
                snaps = self.holders.setdefault(mint, {})
                snaps.setdefault(str(e.get("when")), e.get("holders") or [])
        elif kind == "PRICE":
            self._on_price(mint, e, ts, now, lane_rows)

    def _bought_at(self, mint: str) -> float | None:
        return _s(self.opened[mint]["ts"]) if mint in self.opened else None

    def _on_trade(self, mint: str, e: dict[str, Any], now: float) -> None:
        sale, wallet = self.live.get(mint), e.get("wallet")
        if e.get("side") == "buy":
            self.last_buy[mint] = now
            if sale is not None and wallet not in sale.row["wallets"] + list(self.lane.banned):
                sale.row["wallets"] = [*sale.row["wallets"], wallet]  # as the lane does
            return
        if (
            sale is not None
            and sale.sold_at is None
            and sale.row["reason"] in LIMIT_REASONS
            and wallet in sale.row["wallets"]
        ):
            sale.sold_at = now

    def _on_price(
        self, mint: str, e: dict[str, Any], ts: str, now: float, lane_rows: list[dict[str, Any]]
    ) -> None:
        coin = self.lane.coins[mint]
        # Reason: a price the lane does not believe yet is left out, as in the lane: it acts on the
        # last accepted price and pool, and only a collapsed pool in that quote counts.
        price, liq = coin.price or 0.0, coin.liquidity
        held_quote = coin.held_price is not None
        if mint in self.live:
            quoted = float(e.get("liquidity_usd") or 0.0) if held_quote else liq
            self._advance(self.live[mint], price, liq, quoted, now)
        for r in lane_rows:
            if r["type"] == "OPENED":
                self.opened[r["mint"]] = r
                self.window[r["mint"]] = deque()
                self.peaks[r["mint"]] = 0.0
        if mint in self.window and price and not held_quote:
            ticks = self.window[mint]
            self.peaks[mint] = max(self.peaks[mint], liq)
            ticks.append((now, price, liq))
            while now - ticks[0][0] > WINDOW_S:
                ticks.popleft()
        for r in lane_rows:
            if r["type"] == "HOLD_EXTENDED" and r["mint"] in self.opened:
                self.opened[r["mint"]] = {**self.opened[r["mint"]], "limit_price": r["price"]}
            elif r["type"] == "CLOSED":
                self._on_close(r, now)
        tracked = [m for m, s in self.live.items() if s.tracked]
        for gone in self.clock.tick(ts, mint, tracked):
            self._end_all(self.live[gone], "dead", now)
            self._finish(self.live[gone])
        for sale in list(self.live.values()):
            if now - sale.at > MAX_HOLD_S + DEAD_MIN * 60 + GRACE_S:
                self._end_all(sale, "no_data", now)
                self._finish(sale)
            elif all(sh.end for sh in sale.shadows) and now - sale.at >= self._keep_s(sale):
                self._finish(sale)

    # -- the lane sold a coin --------------------------------------------------------------------

    def _on_close(self, r: dict[str, Any], now: float) -> None:
        mint = r["mint"]
        buy, ticks = self.opened.pop(mint, None), self.window.pop(mint, None)
        peak = self.peaks.pop(mint, 0.0)
        if buy is None or not ticks or r["reason"] not in REASONS or not r["price"]:
            self.holders.pop(mint, None)
            return
        liq = self.lane.coins[mint].liquidity
        pcts = [float(x) for x in self.lane.p.take_profit_close_pct]
        at_open = SHADOW_USD / buy["entry_price"]
        tokens = at_open * max(1 - sum(pcts[: r["steps"]]) / 100, 0.0)
        sale = _Sale(
            mint=mint,
            row={**r, **self._label(ticks, liq, peak), "limit_price": buy.get("limit_price")},
            at=now,
            price=r["price"],
            liquidity=liq,
            peak=peak,
            entry=buy["entry_price"],
            stop=buy["stop_price"],
            tokens_at_open=at_open,
            base_usd=self._proceeds(tokens, r["price"], liq),
            covered_s=self.last_buy.get(mint, now) + self.price_for_min * 60 - now,
            shadows=[_Shadow(v, tokens, r["steps"]) for v in VARIANTS],
            last_price=r["price"],
        )
        self.live[mint] = sale

    @staticmethod
    def _label(ticks: deque[tuple[float, float, float]], liq: float, peak: float) -> dict[str, Any]:
        """What the coin was doing in the window before the sale."""
        prices = [t[1] for t in ticks]
        spread = max(prices) / min(prices) - 1
        top = max(t[2] for t in ticks)
        pool = liq / top if top else 0.0
        times = [t[0] for t in ticks]
        silence = max((b - a for a, b in zip(times, times[1:], strict=False)), default=0.0)
        if times[-1] - times[0] < MIN_SEEN_S or silence > MAX_SILENCE_S:
            state = "unclear"
        elif spread > FLAT_SPREAD:
            state = "moving"
        else:
            steady = pool >= STEADY_POOL and liq >= peak * POOL_LEFT
            state = "flat_steady" if steady else "flat_draining"
        return {"state": state, "spread": round(spread, 4), "pool": round(pool, 4)}

    def _proceeds(self, tokens: float, price: float, liquidity: float) -> float:
        got = tokens * self._fill(price, tokens * price, liquidity, False)
        return max(got - float(self.lane.p.network_fee_usd), 0.0)

    # -- holding on ------------------------------------------------------------------------------

    def _advance(self, s: _Sale, price: float, liq: float, quoted: float, now: float) -> None:
        f, minutes = self.lane.p.filters, (now - s.at) / 60
        s.peak = max(s.peak, liq)
        rug = quoted < s.peak * f.rug_liquidity_fraction
        if rug:
            liq, s.pulled = quoted, True
        for m in CHECKPOINTS:
            if str(m) not in s.path and minutes >= m and (minutes - m) * 60 <= GRACE_S:
                pool_x = liq / s.liquidity if s.liquidity else 0.0
                s.path[str(m)] = [round(price / s.price, 4), round(pool_x, 4)]
        for sh in s.shadows:
            if sh.end is None:
                self._step(s, sh, price, liq, now, rug)
        s.last_price = price

    def _step(self, s: _Sale, sh: _Shadow, price: float, liq: float, now: float, rug: bool) -> None:
        """The lane's exits, in the lane's order, then the variant's own."""
        v, late = sh.variant, now - s.at - sh.variant.max_min * 60
        if late > GRACE_S:
            return self._end(s, sh, "no_data", now)
        if rug:
            return self._sell_all(s, sh, min(price, s.last_price), liq, "rug", now)
        if s.sold_at is not None and now - s.sold_at >= self.lane.p.filters.latency_s:
            return self._sell_all(s, sh, price, liq, "wallet_sold", now)
        if price <= s.stop:
            return self._sell_all(s, sh, price, liq, "stop", now)
        xs, pcts = self.lane.p.take_profit_xs, self.lane.p.take_profit_close_pct
        part = 0.0
        while sh.step < len(xs) and price >= s.entry * float(xs[sh.step]):
            part += s.tokens_at_open * float(pcts[sh.step]) / 100
            sh.step += 1
        if part:
            part = min(part, sh.tokens)
            sh.got_usd += self._proceeds(part, price, liq)
            sh.tokens -= part
        if sh.tokens <= s.tokens_at_open * 1e-9:
            return self._end(s, sh, "ladder_done", now)
        if v.guard and (price < s.price * 0.8 or liq < s.liquidity * STEADY_POOL):
            return self._sell_all(s, sh, price, liq, "guard", now)
        if late >= 0:
            return self._sell_all(s, sh, price, liq, "time", now)
        return None

    def _sell_all(
        self, s: _Sale, sh: _Shadow, price: float, liq: float, end: str, now: float
    ) -> None:
        sh.got_usd += self._proceeds(sh.tokens, price, liq)
        self._end(s, sh, end, now)

    def _end(self, s: _Sale, sh: _Shadow, end: str, now: float) -> None:
        sh.tokens, sh.end, sh.held_min = 0.0, end, (now - s.at) / 60

    def _end_all(self, s: _Sale, end: str, now: float) -> None:
        for sh in s.shadows:
            if sh.end is None:
                self._end(s, sh, end, now)

    @staticmethod
    def _keep_s(s: _Sale) -> float:
        """
        How long a finished sale stays, so its price path reaches as far as prices do.

        Never under ``GRACE_S``: a coin that crashes at once must still get its ``HOLD_WATCH``,
        or its long holds would drop out while those of survivors are scored.
        """
        if s.pulled:
            return GRACE_S
        return max(MAX_HOLD_S if s.tracked else min(s.covered_s, MAX_HOLD_S), GRACE_S)

    def _finish(self, s: _Sale) -> None:
        del self.live[s.mint]
        snaps = self.holders.pop(s.mint, {})
        kept = holders_kept(snaps.get("open", []), snaps.get("sale", []))
        results: dict[str, Any] = {}
        for sh in s.shadows:
            due = s.tracked or s.covered_s >= sh.variant.max_min * 60
            scored = due and sh.end != "no_data"
            diff = round((sh.got_usd - s.base_usd) / SHADOW_USD * 100, 2)
            results[sh.variant.name] = {
                "end": sh.end if scored else ("lost" if due else "not_due"),
                "min": round(sh.held_min, 1),
                "diff_pct": diff if scored else None,
                # Reason: prices that stop unasked may be a restart or a pulled pool. This is
                # the result if it was a pulled pool.
                "if_lost_pct": diff if due and not scored else None,
            }
        r = s.row
        self.rows.append(
            {
                "type": "HOLD_RESULT",
                "ts": r["ts"],
                "mint": s.mint,
                "reason": r["reason"],
                "state": r["state"],
                "spread": r["spread"],
                "pool": r["pool"],
                "holders_kept": None if kept is None else round(kept, 4),
                "held_min": round((s.at - _s(r["opened"])) / 60, 1),
                "sale_x": round(s.price / s.entry, 4),
                # Price at the 30-minute limit when the lane held on past it (ADR-100), else None.
                "limit_x": round(r["limit_price"] / s.entry, 4) if r["limit_price"] else None,
                "tracked": s.tracked,
                "results": results,
                "path": s.path,
            }
        )

    # -- results ---------------------------------------------------------------------------------

    def watching(self) -> list[str]:
        """Coins the watch should keep pricing: those it tracks, and sales made just now."""
        return [m for m, s in self.live.items() if s.tracked or self.now - s.at <= GRACE_S]

    def summary(self) -> dict[str, Any]:
        """Results per group and variant, against the sale the lane made."""
        if self._summary is None or self._summary[0] != len(self.rows):
            self._summary = (len(self.rows), {"sales": len(self.rows), "groups": self._groups()})
        return {**self._summary[1], "watching": self.watching()}

    def _groups(self) -> dict[str, Any]:
        groups: dict[str, list[dict[str, Any]]] = {}
        for r in self.rows:
            # Reason: a sale after an adaptive hold is a later sale; mixed with the 30-minute ones
            # it would blur the numbers the owner decided on (UD-48).
            name = f"{'extended/' if r['limit_x'] else ''}{r['reason']}/{r['state']}"
            groups.setdefault(name, []).append(r)
            if r["state"] == "flat_steady" and r["holders_kept"] is not None:
                who = "holding" if r["holders_kept"] >= HOLDERS_KEPT else "selling"
                groups.setdefault(f"{name}/holders_{who}", []).append(r)
        return {
            name: {"sales": len(rows), "variants": [_score(v.name, rows) for v in VARIANTS]}
            for name, rows in sorted(groups.items())
        }


def _score(variant: str, rows: list[dict[str, Any]]) -> dict[str, Any]:
    mine = [r["results"][variant] for r in rows]
    diffs = sorted(m["diff_pct"] for m in mine if m["diff_pct"] is not None)
    ends: dict[str, int] = {}
    for m in mine:
        ends[m["end"]] = ends.get(m["end"], 0) + 1
    out: dict[str, Any] = {
        "variant": variant,
        "scored": len(diffs),
        "ends": dict(sorted(ends.items())),
    }
    lost = [m["if_lost_pct"] for m in mine if m["if_lost_pct"] is not None]
    if diffs or lost:
        out["avg_if_lost_is_zero_pct"] = round(sum(diffs + lost) / len(diffs + lost), 2)
    if diffs:
        out |= {
            "avg_diff_pct": round(sum(diffs) / len(diffs), 2),
            "median_diff_pct": round(median(diffs), 2),
            "better_share": round(sum(d > 0 for d in diffs) / len(diffs), 3),
            # Reason: one coin that runs 10x can carry an average; without it, does it hold?
            "avg_without_best_pct": round(sum(diffs[:-1]) / (len(diffs) - 1), 2)
            if len(diffs) > 1
            else None,
        }
    return out
