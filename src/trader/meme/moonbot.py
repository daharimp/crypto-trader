"""Moonbot: the meme coin paper bot (ADR-069). PAPER ONLY: simulated money, no wallet, no orders.

The engine reads the recorder's events (ADR-066) in time order and nothing else, so a replay of
recorded days and the live bot run the same code and reach the same state. Restarting the live
bot replays its run from the start instead of saving positions.

A coin is bought only when its safety report passes, it is old and liquid enough and has not
already run up, it is not tied to a known scam wallet, and its entry score qualifies (ADR-070,
``signals.py``): mostly volume, liquidity, buy pressure, VWAP and momentum, with proven wallets
and social attention as extra weight that can never trigger a buy alone. The buy fills at
the *next* snapshot's price, plus price impact and costs (never at the signal
price). Every position has a stop from the moment it opens. Exits: the stop (a gap fills at the
worse snapshot price), a take-profit ladder that moves the stop up after each step, a time
stop, the smart wallets selling, and a rug (liquidity collapsed or the coin vanished), which
writes the rest off at zero.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime
from typing import Any

from trader.meme import ai
from trader.meme.params import MoonbotParams
from trader.meme.signals import PoolSignals
from trader.meme.sprint import SprintStudy
from trader.meme.wallets import ScamBook, WalletBook
from trader.meme.watch import wallet_alert


def _ts(value: Any) -> datetime:
    return datetime.fromisoformat(str(value).replace("Z", "+00:00"))


@dataclass
class Position:
    """One open paper position."""

    pool: str
    token: str
    opened: str
    entry_price: float  # effective price paid per token, costs included
    tokens: float
    tokens_at_open: float
    cost_usd: float
    stop_price: float
    peak_price: float
    stage: int = 0  # take-profit steps done
    wallets: list[str] = field(default_factory=list)
    exit_reason: str | None = None  # set when an exit waits for the next snapshot
    realized_usd: float = 0.0
    pending_sell_pct: float = 0.0  # an AI bank waiting for the next snapshot (ADR-078)
    ai_banks: int = 0


@dataclass
class _Pool:
    token: str
    created: str | None
    first_price: float | None
    price: float | None = None
    liquidity: float | None = None
    peak_liquidity: float = 0.0
    safety: dict[str, Any] | None = None
    missing: int = 0
    pending: dict[str, Any] | None = None  # a buy signal waiting for the next snapshot
    traded: bool = False  # Moonbot already bought in this pool once
    sig: PoolSignals = field(default_factory=PoolSignals)
    skipped: set[str] = field(default_factory=set)  # skip reasons already journaled


class Moonbot:
    """The paper engine."""

    def __init__(
        self,
        params: MoonbotParams,
        trade_from: str | None = None,
        advisor: ai.Advisor | None = None,
        ai_grade_min: int = 60,
        one_buy_per_coin_from: str | None = None,
    ) -> None:
        """
        Create the engine.

        Args:
            params (MoonbotParams): Approved settings.
            trade_from (str | None): ISO time the run started; earlier events only teach the
                wallet and scam books. ``None`` trades from the first event.
            advisor (ai.Advisor | None): The AI step (ADR-078); None runs on the rules alone.
            ai_grade_min (int): Minutes after which an AI call is graded.
            one_buy_per_coin_from (str | None): ISO time the one-buy-per-coin rule starts
                (ADR-092); earlier buys replay as they happened. ``None`` applies it throughout.
        """
        self.p = params
        f = params.filters
        self.trade_from = _ts(trade_from) if trade_from else None
        self.wallets = WalletBook(
            f.wallet_min_tokens,
            f.wallet_min_win_rate,
            f.wallet_win_multiple,
            f.wallet_max_tokens_per_day,
        )
        self.scams = ScamBook(f.scam_early_min, f.scam_min_dump_usd)
        self.pools: dict[str, _Pool] = {}
        self.positions: dict[str, Position] = {}
        self.bought: set[str] = set()  # tokens bought in this run, through any pool
        self.one_buy_from = _ts(one_buy_per_coin_from) if one_buy_per_coin_from else None
        self.cash = float(params.starting_balance_usd)
        self.day: str | None = None
        self.day_start_equity = self.cash
        self.halted_day: str | None = None
        self.closed: list[dict[str, Any]] = []
        self.advisor = advisor
        self.ai_grade_min = ai_grade_min
        self.ai_pending: list[dict[str, Any]] = []
        self.ai_graded: list[dict[str, str]] = []
        self.ai_counts: dict[str, int] = {}
        self.ai_cost_usd = 0.0  # ADR-089: what the applied AI exits and skips gave up
        # Reason: shadow study only (ADR-081); it never moves money or changes a decision.
        self.sprint = SprintStudy(self._fill, float(params.network_fee_usd))

    # -- money -----------------------------------------------------------------------------

    def equity(self) -> float:
        """Cash plus open positions at their last snapshot price (before exit costs)."""
        return self.cash + sum(
            p.tokens * (self.pools[p.pool].price or 0.0) for p in self.positions.values()
        )

    def _fill(self, price: float, usd: float, liquidity: float, buy: bool) -> float:
        # Reason: constant-product pool, about half the liquidity is the quote side, so a trade
        # of ``usd`` moves the price by about 2*usd/liquidity; the swap fee comes on top.
        impact = min(2 * usd / liquidity, 0.9) if liquidity > 0 else 0.9
        fee = float(self.p.swap_fee_pct) / 100
        return price * (1 + impact + fee) if buy else price * max(1 - impact - fee, 0.0)

    # -- event loop ------------------------------------------------------------------------

    def step(self, e: dict[str, Any]) -> list[dict[str, Any]]:
        """
        Apply one recorder event.

        Args:
            e (dict[str, Any]): A recorder event (``POOL_SEEN``, ``SNAPSHOT``, ``SAFETY``,
                ``TRADES`` or ``POOL_DONE``).

        Returns:
            list[dict[str, Any]]: Moonbot journal events (``OPENED``, ``CLOSED``, ``SKIPPED``,
            ``DAY_HALTED``) this event caused.
        """
        kind, pool_addr = e.get("type"), e.get("pool")
        if not pool_addr:
            return []
        now = e["ts"]
        out = self._roll_day(now)
        if kind == "POOL_SEEN":
            self.pools.setdefault(
                pool_addr, _Pool(e["token"], e.get("created_utc"), e.get("price_usd"))
            )
            return out
        pool = self.pools.get(pool_addr)
        if pool is None:
            # Reason: a run that starts mid-day meets pools seen before its first file; the
            # recorder repeats the token on every event, so the pool is rebuilt from here on.
            pool = self.pools[pool_addr] = _Pool(e["token"], None, e.get("price_usd"))
        if kind == "RUG_DETECTED":
            # Reason: the recorder's rug scout (ADR-071) saw it first; the engine's own check
            # on the next snapshot closes any position.
            self.scams.mark_rugged(pool.token)
        elif kind == "SAFETY":
            pool.safety = e
            self.scams.note_safety(pool.token, e)
        elif kind == "TRADES":
            self.wallets.add_trades(pool.token, e.get("trades") or [])
            self.scams.note_trades(pool.token, pool.created, e.get("trades") or [])
            out += self._on_trades(pool_addr, pool, e, now)
        elif kind == "SNAPSHOT":
            out += self._on_snapshot(pool_addr, pool, e, now)
            if self.advisor is not None and not e.get("missing"):
                rugged = pool.token in self.scams.rugged_tokens
                out += ai.grade_due(self, pool_addr, now, rugged)
                if self._trading(now):
                    out += ai.review_positions(self, pool_addr, now)
        elif kind == "POOL_DONE":
            self.sprint.forget(pool_addr)
        if kind == "POOL_DONE" and pool_addr in self.positions:
            out.append(self._close_all(pool_addr, pool.price or 0.0, pool, now, "tracking_ended"))
        return out

    def _trading(self, now: str) -> bool:
        return self.trade_from is None or _ts(now) >= self.trade_from

    def _roll_day(self, now: str) -> list[dict[str, Any]]:
        day = now[:10]
        if day != self.day:
            self.day = day
            self.day_start_equity = self.equity()
        limit = float(self.p.daily_loss_limit_pct) / 100
        # Reason: 0 means no daily stop (owner choice 2026-12-15); per-trade stops still apply.
        if (
            limit > 0
            and self.halted_day != day
            and self.equity() <= self.day_start_equity * (1 - limit)
        ):
            self.halted_day = day
            return [{"type": "DAY_HALTED", "ts": now, "equity_usd": round(self.equity(), 2)}]
        return []

    # -- entries ---------------------------------------------------------------------------

    def _gate(self, pool: _Pool, now: str) -> str | None:
        """Why this coin may not be bought now, or None when it may."""
        f = self.p.filters
        s = pool.safety
        if s is None:
            return "no_safety_report"
        if s.get("rugged") or self.scams.is_tainted(pool.token, s):
            return "scam_tie"
        if f.require_mint_revoked and not s.get("mint_authority_revoked"):
            return "mint_authority"
        if f.require_freeze_revoked and not s.get("freeze_authority_revoked"):
            return "freeze_authority"
        if (s.get("top10_pct_ex_pools") or 0.0) > f.max_top10_pct:
            return "holder_concentration"
        if (s.get("lp_locked_pct") or 0.0) < f.min_lp_locked_pct:
            return "lp_unlocked"
        if (s.get("insider_networks") or 0) > f.max_insider_networks:
            return "insiders"
        created = pool.created and _ts(pool.created)
        if created and (_ts(now) - created).total_seconds() / 60 < f.min_age_min:
            return "too_young"
        if (pool.liquidity or 0.0) < f.min_liquidity_usd:
            return "low_liquidity"
        if pool.first_price and pool.price and pool.price > pool.first_price * f.max_run_up_x:
            return "ran_up"
        return None

    def _bought_before(self, token: str, now: str) -> bool:
        """Whether this run already bought the coin, in any of its pools (ADR-092)."""
        on = self.one_buy_from is None or _ts(now) >= self.one_buy_from
        return on and token in self.bought

    def _on_trades(
        self, addr: str, pool: _Pool, e: dict[str, Any], now: str
    ) -> list[dict[str, Any]]:
        trades = e.get("trades") or []
        pos = self.positions.get(addr)
        out: list[dict[str, Any]] = []
        if pos is not None:
            creator = (pool.safety or {}).get("creator")
            if alert := wallet_alert(addr, pool.token, trades, creator, self.scams.reasons, now):
                out.append(alert)
            sellers = {t["wallet"] for t in trades if t.get("kind") == "sell"}
            # Reason: these proven wallets added weight to the buy; when half of them sell,
            # that part of the reason for holding is gone.
            if pos.wallets and len(sellers & set(pos.wallets)) * 2 >= len(pos.wallets):
                pos.exit_reason = pos.exit_reason or "smart_wallets_sold"
            return out
        smart = self.wallets.is_smart
        buys = [t for t in trades if t.get("kind") == "buy" and smart(t.get("wallet") or "")]
        pool.sig.note_smart_buys(buys, pool.created, self.p.signals)
        return out

    def _consider(self, addr: str, pool: _Pool, now: str) -> list[dict[str, Any]]:
        """Score the coin on this snapshot; a qualifying coin waits for the next snapshot."""
        if pool.traded or pool.pending is not None or not self._trading(now):
            return []
        s = self.p.signals
        if not pool.sig.qualifies(s):
            return []
        total, market, passed = pool.sig.score(s)
        reason = self._gate(pool, now)
        if reason is None and self._bought_before(pool.token, now):
            reason = "coin_already_bought"
        if reason is None and len(self.positions) >= self.p.max_open_positions:
            reason = "max_open_positions"
        if reason is None and self.halted_day == now[:10]:
            reason = "daily_loss_limit"
        if reason is not None:
            self.sprint.candidate(addr, reason)
            if reason in pool.skipped:
                return []
            pool.skipped.add(reason)
            return [
                {
                    "type": "SKIPPED",
                    "ts": now,
                    "pool": addr,
                    "token": pool.token,
                    "reason": reason,
                    "score": total,
                    "checks": passed,
                }
            ]
        pool.pending = {
            "score": total,
            "market_score": market,
            "checks": passed,
            "wallets": sorted(pool.sig.early_wallets | pool.sig.large_buy_wallets),
        }
        # Reason: the AI may veto the buy before it fills (ADR-078); a skip clears ``pending``.
        return ai.review_entry(self, addr, now, pool.pending)

    def size_pct(self, score: float | None) -> float:
        """
        Share of equity a buy spends: flat, or by entry score inside the owner's range (ADR-075).

        The weakest qualifying score (``min_score``) buys the minimum, a perfect score (every
        check's points) the maximum, straight-line between. Without a score a ranged account
        buys the minimum, never more.

        Args:
            score (float | None): The entry score from ``signals``.

        Returns:
            float: % of equity.
        """
        high, low = float(self.p.position_pct_of_equity), self.p.min_position_pct_of_equity
        if low is None:
            return high
        s = self.p.signals
        top = sum(s.points.values())
        if score is None or top <= s.min_score:
            return float(low)
        frac = min(max((float(score) - s.min_score) / (top - s.min_score), 0.0), 1.0)
        return float(low) + (high - float(low)) * frac

    def _open(self, addr: str, pool: _Pool, price: float, now: str) -> dict[str, Any] | None:
        signal, pool.pending = pool.pending or {}, None
        wallets = list(signal.get("wallets") or [])
        if self._gate(pool, now) is not None or len(self.positions) >= self.p.max_open_positions:
            return None  # Reason: the coin changed between the signal and the fill
        if self._bought_before(pool.token, now):
            return None  # Reason: two pools of one coin can signal before either buy fills
        usd = self.equity() * self.size_pct(signal.get("score")) / 100
        fee = float(self.p.network_fee_usd)
        if usd <= fee or usd + fee > self.cash:
            return None
        paid = self._fill(price, usd, pool.liquidity or 0.0, buy=True)
        tokens = usd / paid
        pos = Position(
            pool=addr,
            token=pool.token,
            opened=now,
            entry_price=paid,
            tokens=tokens,
            tokens_at_open=tokens,
            cost_usd=usd + fee,
            stop_price=paid * (1 - float(self.p.stop_loss_pct) / 100),
            peak_price=price,
            wallets=wallets,
        )
        self.cash -= usd + fee
        self.positions[addr] = pos
        pool.traded = True
        self.bought.add(pool.token)
        return {
            "type": "OPENED",
            "ts": now,
            "pool": addr,
            "token": pool.token,
            "usd": round(usd, 2),
            "size_pct": round(usd / max(self.equity(), 1e-9) * 100, 2),
            "price": price,
            "entry_price": paid,
            "stop_price": pos.stop_price,
            "wallets": wallets,
            "liquidity_usd": pool.liquidity,
            "score": signal.get("score"),
            "market_score": signal.get("market_score"),
            "checks": signal.get("checks"),
        }

    # -- exits -----------------------------------------------------------------------------

    def _sell(self, pos: Position, pool: _Pool, tokens: float, price: float) -> float:
        tokens = min(tokens, pos.tokens)
        got = tokens * self._fill(price, tokens * price, pool.liquidity or 0.0, buy=False)
        got = max(got - float(self.p.network_fee_usd), 0.0)
        pos.tokens -= tokens
        pos.realized_usd += got
        self.cash += got
        return got

    def _close_all(
        self, addr: str, price: float, pool: _Pool, now: str, reason: str
    ) -> dict[str, Any]:
        pos = self.positions.pop(addr)
        if reason == "rug":
            pos.tokens = 0.0  # Reason: no liquidity, nothing can be sold
        else:
            self._sell(pos, pool, pos.tokens, price)
        pnl = pos.realized_usd - pos.cost_usd
        row = {
            "type": "CLOSED",
            "ts": now,
            "pool": addr,
            "token": pos.token,
            "reason": reason,
            "price": price,
            "pnl_usd": round(pnl, 2),
            "pnl_pct": round(pnl / pos.cost_usd * 100, 2),
            "stage": pos.stage,
            "opened": pos.opened,
        }
        self.closed.append(row)
        return row

    def _on_snapshot(
        self, addr: str, pool: _Pool, e: dict[str, Any], now: str
    ) -> list[dict[str, Any]]:
        f = self.p.filters
        if e.get("missing"):
            pool.missing += 1
        else:
            pool.missing = 0
            pool.price, pool.liquidity = e.get("price_usd"), e.get("liquidity_usd")
            pool.peak_liquidity = max(pool.peak_liquidity, pool.liquidity or 0.0)
            pool.sig.add_snapshot(e)
        rug = pool.missing >= 2 or (
            pool.liquidity is not None
            and pool.peak_liquidity > 0
            and pool.liquidity < pool.peak_liquidity * f.rug_liquidity_fraction
        )
        if rug:
            self.scams.mark_rugged(pool.token)
        price = None if e.get("missing") else pool.price
        self.sprint.on_snapshot(addr, pool.created, price, pool.liquidity, rug, now)
        out: list[dict[str, Any]] = []
        pos = self.positions.get(addr)
        if pos is None:
            if e.get("missing") or not pool.price:
                return out
            if rug:
                pool.pending = None
            elif pool.pending is not None:
                if (opened := self._open(addr, pool, pool.price, now)) is not None:
                    out.append(opened)
            else:
                out += self._consider(addr, pool, now)
            return out
        if rug:
            return [self._close_all(addr, 0.0, pool, now, "rug")]
        if not price:
            return out
        pos.peak_price = max(pos.peak_price, price)
        if price <= pos.stop_price:
            return [
                self._close_all(
                    addr,
                    price,
                    pool,
                    now,
                    "stop" if pos.stage == 0 else f"stop_after_tp{pos.stage}",
                )
            ]
        if pos.exit_reason:
            return [self._close_all(addr, price, pool, now, pos.exit_reason)]
        if pos.pending_sell_pct:
            pct, pos.pending_sell_pct = pos.pending_sell_pct, 0.0
            self._sell(pos, pool, pos.tokens * pct / 100, price)
            pos.ai_banks += 1
            out.append({"type": "TAKE_PROFIT", "ts": now, "pool": addr, "step": 0, "price": price})
            if pos.tokens <= 0:
                return out + [self._close_all(addr, price, pool, now, "ai_take_profit")]
        p = self.p
        if pos.stage == 0 and price >= pos.entry_price * float(p.take_profit_1_x):
            self._sell(
                pos, pool, pos.tokens_at_open * float(p.take_profit_1_close_pct) / 100, price
            )
            pos.stage, pos.stop_price = 1, max(pos.stop_price, pos.entry_price)
            out.append({"type": "TAKE_PROFIT", "ts": now, "pool": addr, "step": 1, "price": price})
        if pos.stage == 1 and price >= pos.entry_price * float(p.take_profit_2_x):
            self._sell(
                pos, pool, pos.tokens_at_open * float(p.take_profit_2_close_pct) / 100, price
            )
            pos.stage = 2
            pos.stop_price = max(pos.stop_price, pos.entry_price * float(p.take_profit_1_x))
            out.append({"type": "TAKE_PROFIT", "ts": now, "pool": addr, "step": 2, "price": price})
        if pos.stage == 2:
            trail = pos.peak_price * (1 - float(p.trail_pct_after_tp2) / 100)
            pos.stop_price = max(pos.stop_price, trail)
        if pos.tokens <= 0:
            return out + [self._close_all(addr, price, pool, now, "ladder_done")]
        age_h = (_ts(now) - _ts(pos.opened)).total_seconds() / 3600
        gain = price / pos.entry_price - 1
        if (
            pos.stage == 0
            and age_h >= float(p.time_stop_hours)
            and gain * 100 < float(p.time_stop_min_gain_pct)
        ):
            out.append(self._close_all(addr, price, pool, now, "time_stop"))
        return out

    def summary(self) -> dict[str, Any]:
        """Account totals for status output."""
        wins = [c for c in self.closed if c["pnl_usd"] > 0]
        return {
            "equity_usd": round(self.equity(), 2),
            "cash_usd": round(self.cash, 2),
            "open": [asdict(p) for p in self.positions.values()],
            "closed_trades": len(self.closed),
            "win_rate": round(len(wins) / len(self.closed), 3) if self.closed else None,
            "net_pnl_usd": round(sum(c["pnl_usd"] for c in self.closed), 2),
            "smart_wallets": len(self.wallets.smart_wallets()),
            "scam_wallets": len(self.scams.wallets),
            "scam_wallet_reasons": self.scams.counts(),
            "rugged_coins": len(self.scams.rugged_tokens),
            "ai_applied": dict(sorted(self.ai_counts.items())),
            "ai_cost_usd": round(self.ai_cost_usd, 2),
            "ai_acting": self.advisor is not None
            and self.advisor.mode == "act"
            and self.advisor.act_until is None,
            "ai_record": ai.track_record(self),
            "sprint_study": self.sprint.summary(),
        }
