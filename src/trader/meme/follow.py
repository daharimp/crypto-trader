"""Wallet-follow lane (ADR-085): buy behind proven meme wallets, sell when they sell. PAPER ONLY.

Owner, 2026-12-17: "it's just about tracking those buys, getting in on the right coin, and then
selling before those wallets sell out". Simulated money only: no wallet, no keys, no orders.

The lane replays the wallet watch's events (``walletwatch.py``) in time order, like Moonbot, so
a restart rebuilds the same state. When a followed wallet buys a young coin (its pair at most
``max_pair_age_min`` old) for at least ``min_follow_sol``, the lane buys on the first price at
least ``latency_s`` later (a real copy trade is never first), with price impact and costs on
top. Exits, checked on every price: the owner's 30% stop, a third sold at each of 2x, 3x and
5x, a 30-minute time limit, a rug (liquidity below 10% of its peak: whatever is left is sold),
and, first of all, any followed wallet in the position selling: the lane sells everything on
the next price. A wallet whose last ``drop_after_losses`` followed trades all lost is no longer
followed in this run (wash and decoy wallets fall out this way). A price more than
``max_tick_jump_x`` times the last one is held until the next price confirms it and the pool is
large enough to have made it (ADR-111). A coin whose
pool holds less than ``min_liquidity_usd`` at the buy is skipped (ADR-093). A held coin without
a price for ``unpriced_close_min`` minutes is booked as a full loss (ADR-098). From
``adaptive_hold_from`` on, a coin at the time limit is held up to ``hold_max_min`` while its
price and pool keep up (ADR-100).
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from trader.meme.follow_extend import AdaptiveHold
from trader.meme.follow_jump import JumpCheck
from trader.meme.follow_params import FollowConfigUnresolvedError as FollowConfigUnresolvedError
from trader.meme.follow_params import FollowFilters as FollowFilters
from trader.meme.follow_params import FollowParams as FollowParams
from trader.meme.follow_params import load_follow_params as load_follow_params
from trader.meme.follow_unpriced import UnpricedClock
from trader.meme.wallets import ScamBook, WalletBook


def follow_candidates(
    wallets: WalletBook, scams: ScamBook, f: FollowFilters, today: str, banned: set[str]
) -> list[str]:
    """
    Wallets worth following now, best record first (Moonbot writes them for the watch).

    A candidate traded at least ``list_min_closed`` coins in and out, won on at least
    ``list_min_win_rate`` of them (Moonbot's win multiple), made money overall, is not a bot
    (Moonbot's daily coin cap), traded within ``list_active_days``, and was never a creator or
    insider of a rugged coin. Early dumpers stay in: they are the players who sold before the
    rug, which is the game the owner wants to play.
    """
    last_day: dict[str, str] = {}
    for wallet, day in wallets._days:  # noqa: SLF001 (same package, read-only)
        if day > last_day.get(wallet, ""):
            last_day[wallet] = day
    cutoff = _day_minus(today, f.list_active_days)
    ranked = []
    for wallet, day in last_day.items():
        if day < cutoff or wallet in banned:
            continue
        if scams.reasons.get(wallet, set()) & {"creator", "insider"}:
            continue
        st = wallets.stats(wallet)
        busy_ok = wallets._busiest.get(wallet, 0) <= wallets.max_tokens_per_day  # noqa: SLF001
        if (
            st.closed >= f.list_min_closed
            and st.win_rate >= f.list_min_win_rate
            and st.profit_usd > 0
            and busy_ok
        ):
            ranked.append((st.profit_usd, wallet))
    ranked.sort(reverse=True)
    return [w for _, w in ranked[: f.list_max_wallets]]


def _day_minus(day: str, days: int) -> str:
    from datetime import date, timedelta

    try:
        return (date.fromisoformat(day) - timedelta(days=days)).isoformat()
    except ValueError:
        return ""


def _ts(value: str) -> datetime:
    return datetime.fromisoformat(value)


@dataclass
class FollowPosition:
    """One open paper position."""

    mint: str
    opened: str
    entry_price: float
    tokens: float
    tokens_at_open: float
    cost_usd: float
    stop_price: float
    wallets: list[str]
    step: int = 0
    realized_usd: float = 0.0
    exit_reason: str | None = None
    exit_after: str | None = None
    peak_liquidity: float = 0.0
    hold_high: float | None = None  # highest price since the time limit, once held past it
    hold_pool: float = 0.0  # pool size at the time limit


@dataclass
class _Coin:
    price: float | None = None
    prev_price: float | None = None
    held_price: float | None = None
    jump_refused: bool = False  # the held jump was refused and journaled (ADR-111)
    liquidity: float = 0.0
    pair_created_ms: float | None = None
    signal: dict[str, Any] | None = None
    traded: bool = False


@dataclass
class FollowLane:
    """The paper engine."""

    p: FollowParams
    trade_from: str | None = None
    # When ``min_liquidity_usd`` starts (ADR-093); earlier buys replay as they happened.
    # None applies it throughout.
    min_liquidity_from: str | None = None
    # The same for closing coins without a price (ADR-098).
    unpriced_from: str | None = None
    # When coins may first be held past the time limit (ADR-100). None keeps the time limit.
    adaptive_hold_from: str | None = None
    # When a repeated jump must also fit the pool's size (ADR-111). None never checks it.
    jump_pool_from: str | None = None
    cash: float = 0.0
    coins: dict[str, _Coin] = field(default_factory=dict)
    positions: dict[str, FollowPosition] = field(default_factory=dict)
    closed: list[dict[str, Any]] = field(default_factory=list)
    record: dict[str, list[float]] = field(default_factory=dict)  # wallet -> followed P&L
    banned: set[str] = field(default_factory=set)
    late_signals: int = 0

    def __post_init__(self) -> None:
        """Start with the approved paper balance."""
        self.cash = float(self.p.starting_balance_usd)
        self.hold = AdaptiveHold(
            limit_min=float(self.p.time_stop_min),
            max_min=float(self.p.hold_max_min),
            price_drop_pct=float(self.p.hold_price_drop_pct),
            pool_drop_pct=float(self.p.hold_pool_drop_pct),
            since=self.adaptive_hold_from,
        )
        self.jump = JumpCheck(self.jump_pool_from)
        self.unpriced = UnpricedClock(self.p.filters.unpriced_close_min, self.unpriced_from)

    def equity(self) -> float:
        """Cash plus open positions at their last price."""
        return self.cash + sum(
            pos.tokens * (self.coins[m].price or 0.0) for m, pos in self.positions.items()
        )

    def _fill(self, price: float, usd: float, liquidity: float, buy: bool) -> float:
        """
        Average price per token for a swap of ``usd`` worth in a constant-product pool.

        Half of ``liquidity`` is the pool's quote side. Buying ``usd`` costs on average
        ``price * (1 + 2*usd/liquidity)``; selling tokens worth ``usd`` returns
        ``usd / (1 + 2*usd/liquidity)``, which can never exceed the quote side however many
        tokens are sold. The swap fee comes off each side. An empty pool fills nothing.
        """
        # Reason: the old linear model capped impact at 90%, so a sale far larger than the
        # pool still returned 10% of its paper value: a rug priced from another market booked
        # +$482k on a $423 position (Dec 17). Constant-product math bounds every sale.
        fee = float(self.p.swap_fee_pct) / 100
        if liquidity <= 0:
            return float("inf") if buy else 0.0
        ratio = 2 * usd / liquidity
        return price * (1 + ratio) * (1 + fee) if buy else price / (1 + ratio) * (1 - fee)

    def step(self, e: dict[str, Any]) -> list[dict[str, Any]]:
        """Apply one watch event (``WALLET_TRADE`` or ``PRICE``); returns journal rows."""
        mint, now = e.get("mint"), e.get("ts")
        if not mint or not now:
            return []
        coin = self.coins.setdefault(mint, _Coin())
        if e.get("type") == "WALLET_TRADE":
            return self._on_trade(mint, coin, e, now)
        if e.get("type") == "PRICE":
            rows = self._on_price(mint, coin, e, now)
            # Reason: a refused quote is no price at all, so the coin's 30 minutes without a
            # price (ADR-098) keep counting while it repeats.
            priced = "" if coin.jump_refused else mint
            for gone in self.unpriced.tick(now, priced, self.positions):
                rows.append(self._close(gone, self.coins[gone], 0.0, now, "unpriced"))
            return rows
        return []

    def _trading(self, now: str) -> bool:
        return self.trade_from is None or now >= self.trade_from

    def _on_trade(
        self, mint: str, coin: _Coin, e: dict[str, Any], now: str
    ) -> list[dict[str, Any]]:
        wallet, f = e["wallet"], self.p.filters
        pos = self.positions.get(mint)
        if e["side"] == "sell":
            if pos is not None and wallet in pos.wallets and pos.exit_reason is None:
                pos.exit_reason, pos.exit_after = "wallet_sold", now
            return []
        if pos is not None:
            if wallet not in pos.wallets and wallet not in self.banned:
                pos.wallets.append(wallet)  # another proven wallet in the same coin
            return []
        if not self._trading(now) or coin.traded or coin.signal is not None:
            return []
        if wallet in self.banned or float(e.get("sol") or 0.0) < f.min_follow_sol:
            return []
        lag = e.get("lag_s")
        if lag is not None and float(lag) > f.max_signal_lag_s:
            self.late_signals += 1
            return []
        coin.signal = {"wallet": wallet, "ts": now, "sol": e.get("sol")}
        return []

    def _skip(self, mint: str, coin: _Coin, now: str, reason: str) -> list[dict[str, Any]]:
        signal, coin.signal = coin.signal or {}, None
        coin.traded = True
        row = {"type": "SKIPPED", "ts": now, "mint": mint, "reason": reason}
        return [{**row, "wallet": signal.get("wallet")}]

    def _on_price(
        self, mint: str, coin: _Coin, e: dict[str, Any], now: str
    ) -> list[dict[str, Any]]:
        held = self._hold_jump(mint, coin, e, now)
        if held is not None:
            return held
        coin.prev_price = coin.price
        coin.price = float(e.get("price_usd") or 0.0) or coin.price
        coin.liquidity = float(e.get("liquidity_usd") or 0.0)
        coin.pair_created_ms = e.get("pair_created_ms") or coin.pair_created_ms
        if mint in self.positions:
            return self._manage(mint, coin, now)
        sig = coin.signal
        if sig is None or not coin.price:
            return []
        waited = (_ts(now) - _ts(sig["ts"])).total_seconds()
        f = self.p.filters
        if waited < f.latency_s:
            return []
        if waited > f.max_fill_wait_s:
            return self._skip(mint, coin, now, "no_price_in_time")
        if coin.pair_created_ms:
            age_min = (_ts(now).timestamp() * 1000 - float(coin.pair_created_ms)) / 60000
            if age_min > f.max_pair_age_min:
                return self._skip(mint, coin, now, "not_early")
        if len(self.positions) >= self.p.max_open_positions:
            return self._skip(mint, coin, now, "max_open_positions")
        if coin.liquidity <= 0:
            return self._skip(mint, coin, now, "no_liquidity")  # nothing to buy from
        floor_on = self.min_liquidity_from is None or now >= self.min_liquidity_from
        if floor_on and coin.liquidity < f.min_liquidity_usd:
            return self._skip(mint, coin, now, "small_pool")
        return self._open(mint, coin, now)

    def _hold_jump(
        self, mint: str, coin: _Coin, e: dict[str, Any], now: str
    ) -> list[dict[str, Any]] | None:
        """
        Hold a price that jumps more than ``max_tick_jump_x`` above the last one.

        Returns journal rows when the price is held (the tick is otherwise ignored), or
        None when the price is accepted (no jump, or the next price confirmed it and the
        pool is large enough for it).
        """
        # Reason: on Dec 17 19:30 one quote said $433.95 for a coin bought at $0.0000129
        # (33.7 million x). It filled all three take-profit steps at once and booked
        # +$52,883 on a $189 position. Real prices arrive every 20 s and do not move like
        # that between two quotes, so a jump must show up twice before the lane acts on it.
        new = float(e.get("price_usd") or 0.0)
        last, held = coin.price, coin.held_price
        if not last or not new or new <= last * self.p.filters.max_tick_jump_x:
            coin.held_price, coin.jump_refused = None, False
            return None
        liq = float(e.get("liquidity_usd") or 0.0)
        repeated = held is not None and held / 2 <= new <= held * 2
        # Reason: a fake quote can also move more than 2x between ticks, so every jump after the
        # first is judged on its pool, not only one that repeats.
        refused = held is not None and self.jump.refuses(now, last, new, coin.liquidity, liq)
        if repeated and not refused:
            coin.held_price, coin.jump_refused = None, False
            return None  # confirmed by a second price
        coin.held_price = new
        rows: list[dict[str, Any]] = [
            {
                "type": "PRICE_HELD",
                "ts": now,
                "mint": mint,
                "price": new,
                "last_price": last,
                "pair": e.get("pair"),
            }
        ]
        if refused:
            # Reason: a bad quote can come back every 20 s, so only its first refusal is journaled.
            sizes = {"liquidity_usd": liq, "last_liquidity_usd": coin.liquidity}
            rows = [] if coin.jump_refused else [{**rows[0], "reason": "pool_too_small", **sizes}]
        coin.jump_refused = refused
        pos = self.positions.get(mint)
        frac = self.p.filters.rug_liquidity_fraction
        if pos is not None and pos.peak_liquidity and liq < pos.peak_liquidity * frac:
            # Reason: a collapsing pool is still a rug; sell at the last good price.
            coin.liquidity = liq
            rows.append(self._close(mint, coin, last, now, "rug"))
        elif pos is not None and not refused:
            # Reason: a wallet sale or the time limit must not wait for a confirmed quote.
            rows += self._manage(mint, coin, now)  # at the last accepted price
        return rows

    def _open(self, mint: str, coin: _Coin, now: str) -> list[dict[str, Any]]:
        sig, coin.signal = coin.signal or {}, None
        usd = self.equity() * float(self.p.position_pct_of_equity) / 100
        fee = float(self.p.network_fee_usd)
        if usd <= fee or usd + fee > self.cash or not coin.price:
            return []
        paid = self._fill(coin.price, usd, coin.liquidity, buy=True)
        tokens = usd / paid
        pos = FollowPosition(
            mint=mint,
            opened=now,
            entry_price=paid,
            tokens=tokens,
            tokens_at_open=tokens,
            cost_usd=usd + fee,
            stop_price=paid * (1 - float(self.p.stop_loss_pct) / 100),
            wallets=[sig["wallet"]],
            peak_liquidity=coin.liquidity,
        )
        self.cash -= usd + fee
        self.positions[mint] = pos
        coin.traded = True
        return [
            {
                "type": "OPENED",
                "ts": now,
                "mint": mint,
                "wallet": sig["wallet"],
                "wallet_buy_ts": sig["ts"],
                "wallet_sol": sig.get("sol"),
                "usd": round(usd, 2),
                "price": coin.price,
                "entry_price": paid,
                "stop_price": pos.stop_price,
                "liquidity_usd": coin.liquidity,
            }
        ]

    def _sell(self, pos: FollowPosition, coin: _Coin, tokens: float, price: float) -> None:
        tokens = min(tokens, pos.tokens)
        got = tokens * self._fill(price, tokens * price, coin.liquidity, buy=False)
        got = max(got - float(self.p.network_fee_usd), 0.0)
        pos.tokens -= tokens
        pos.realized_usd += got
        self.cash += got

    def _manage(self, mint: str, coin: _Coin, now: str) -> list[dict[str, Any]]:
        pos, price = self.positions[mint], coin.price or 0.0
        pos.peak_liquidity = max(pos.peak_liquidity, coin.liquidity)
        f = self.p.filters
        if pos.peak_liquidity and coin.liquidity < pos.peak_liquidity * f.rug_liquidity_fraction:
            # Reason: pulling liquidity never raises what the tokens fetch. A price far above
            # the last one at the moment of a collapse comes from another market (the deepest
            # pair switched to a pool quoted in some other token), so sell at no more than
            # the last price before it.
            rug_price = min(price, coin.prev_price or price)
            return [self._close(mint, coin, rug_price, now, "rug")]
        if pos.exit_reason and now >= (pos.exit_after or now):
            waited = (_ts(now) - _ts(pos.exit_after or now)).total_seconds()
            if waited >= f.latency_s:
                return [self._close(mint, coin, price, now, pos.exit_reason)]
        if price <= pos.stop_price:
            return [self._close(mint, coin, price, now, "stop")]
        out: list[dict[str, Any]] = []
        xs, pcts = self.p.take_profit_xs, self.p.take_profit_close_pct
        to_sell = 0.0
        while pos.step < len(xs) and price >= pos.entry_price * float(xs[pos.step]):
            to_sell += pos.tokens_at_open * float(pcts[pos.step]) / 100
            pos.step += 1
            out.append(
                {"type": "TAKE_PROFIT", "ts": now, "mint": mint, "step": pos.step, "price": price}
            )
        if to_sell:
            # Reason: steps hit on the same price go out as one swap, so they share the pool
            # instead of each taking the whole of it.
            self._sell(pos, coin, to_sell, price)
        if pos.tokens <= 1e-12:
            return out + [self._close(mint, coin, price, now, "ladder_done")]
        return out + self._time_limit(mint, coin, price, now)

    def _time_limit(self, mint: str, coin: _Coin, price: float, now: str) -> list[dict[str, Any]]:
        """Sell at the time limit, or hold on while the coin keeps up (ADR-100)."""
        pos = self.positions[mint]
        age_min = (_ts(now) - _ts(pos.opened)).total_seconds() / 60
        if age_min < self.hold.limit_min:
            return []
        if pos.hold_high is None:
            if not self.hold.starts(now) or age_min >= self.hold.max_min:
                return [self._close(mint, coin, price, now, "time_stop")]
            pos.hold_high, pos.hold_pool = price, coin.liquidity
            row = {"type": "HOLD_EXTENDED", "ts": now, "mint": mint, "price": price}
            return [{**row, "liquidity_usd": coin.liquidity}]
        pos.hold_high = max(pos.hold_high, price)
        why = self.hold.ends(age_min, price, pos.hold_high, coin.liquidity, pos.hold_pool)
        return [self._close(mint, coin, price, now, why)] if why else []

    def _close(self, mint: str, coin: _Coin, price: float, now: str, reason: str) -> dict[str, Any]:
        pos = self.positions.pop(mint)
        self._sell(pos, coin, pos.tokens, price)
        pnl = pos.realized_usd - pos.cost_usd
        row = {
            "type": "CLOSED",
            "ts": now,
            "mint": mint,
            "reason": reason,
            "price": price,
            "pnl_usd": round(pnl, 2),
            "pnl_pct": round(pnl / pos.cost_usd * 100, 2),
            "steps": pos.step,
            "wallets": pos.wallets,
            "opened": pos.opened,
        }
        self.closed.append(row)
        leader = pos.wallets[0]
        history = self.record.setdefault(leader, [])
        history.append(pnl)
        n = self.p.filters.drop_after_losses
        if len(history) >= n and all(x <= 0 for x in history[-n:]):
            self.banned.add(leader)
            row["wallet_dropped"] = leader
        return row

    def summary(self) -> dict[str, Any]:
        """Account totals for status output and the ops repo."""
        wins = [c for c in self.closed if c["pnl_usd"] > 0]
        reasons: dict[str, int] = {}
        for c in self.closed:
            reasons[c["reason"]] = reasons.get(c["reason"], 0) + 1
        best = sorted(self.record.items(), key=lambda kv: sum(kv[1]), reverse=True)
        return {
            "equity_usd": round(self.equity(), 2),
            "cash_usd": round(self.cash, 2),
            "open": [asdict(p) for p in self.positions.values()],
            "closed_trades": len(self.closed),
            "win_rate": round(len(wins) / len(self.closed), 3) if self.closed else None,
            "net_pnl_usd": round(sum(c["pnl_usd"] for c in self.closed), 2),
            "close_reasons": dict(sorted(reasons.items())),
            "wallets_followed_with_trades": len(self.record),
            "wallets_dropped": sorted(self.banned),
            "late_signals_skipped": self.late_signals,
            "top_wallets": [
                {"wallet": w, "trades": len(r), "pnl_usd": round(sum(r), 2)} for w, r in best[:10]
            ],
        }


def write_banned(path: Path, lane: FollowLane) -> None:
    """Save the run's dropped wallets so Moonbot leaves them off the follow list."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"wallets": sorted(lane.banned)}), encoding="utf-8")


def read_banned(path: Path) -> set[str]:
    """The dropped wallets (none when the file is missing or unreadable)."""
    try:
        return {str(w) for w in json.loads(path.read_text(encoding="utf-8")).get("wallets", [])}
    except (OSError, ValueError, AttributeError):
        return set()
