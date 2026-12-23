"""Paper perps account: simulated opens, closes, borrow fees, and liquidations (ADR-025).

Nothing here talks to a venue. Prices are passed in by the caller. Every state change is
appended to ``events`` so a run can be journaled and replayed.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import ROUND_DOWN, Decimal
from typing import Any

from .chart_levels import chart_take_profit
from .math import PerpSide, fee_usd, is_liquidatable, pnl_usd, price_text, remaining_collateral
from .params import PerpsParams
from .position import PerpPosition
from .risk import AccountView, PerpRiskDecision, check_open, size_open

HUNDRED = Decimal(100)
CENT = Decimal("0.01")
# Reason: borrow is accrued to a millionth of a dollar and only becomes whole cents when it
# is paid at a close. Rounding every accrual to a cent charged nothing at all on an hourly
# position under about $300 and mis-charged small 4h ones (ADR-051).
BORROW_UNIT = Decimal("0.000001")


@dataclass
class PaperPerpsAccount:
    """A simulated perps account funded with paper collateral."""

    params: PerpsParams
    cash_usd: Decimal
    day_start_equity_usd: Decimal
    day: str
    positions: dict[str, PerpPosition] = field(default_factory=dict)
    realized_pnl_usd: Decimal = Decimal(0)
    fees_paid_usd: Decimal = Decimal(0)
    halted: bool = False
    events: list[dict[str, Any]] = field(default_factory=list)
    # Typical daily move per market, set by the caller before signals are applied; used
    # only when leverage is assessed from volatility (ADR-032).
    daily_moves: dict[str, Decimal] = field(default_factory=dict)
    # ADR-038: markets stopped out today (no new open until the next UTC day), and whether
    # today's loss reached the daily loss limit (alerted once per day).
    stopped_today: set[str] = field(default_factory=set)
    day_halted: bool = False
    # ADR-053: when each market resting after a losing trade may open again (off by default).
    cooldown_until: dict[str, datetime] = field(default_factory=dict)
    # ADR-054: each market's confidence at this decision (0 to 1), set by the caller.
    confidence: dict[str, Decimal] = field(default_factory=dict)
    # ADR-059: markets whose last trade today closed with a net gain (the AI may re-enter them).
    won_today: set[str] = field(default_factory=set)
    # ADR-079: each market's confirmed 4h swing (highs, lows), set by the caller before
    # signals are applied; read only when TP1 is placed from the chart.
    chart_levels: dict[str, tuple[list[Decimal], list[Decimal]]] = field(default_factory=dict)

    @classmethod
    def start(cls, params: PerpsParams, now: datetime) -> PaperPerpsAccount:
        """
        Open a fresh account with the configured starting collateral.

        Args:
            params (PerpsParams): Resolved parameters.
            now (datetime): Start time (UTC).

        Returns:
            PaperPerpsAccount: Account.
        """
        cash = params.starting_collateral_usd
        acct = cls(params, cash, cash, now.date().isoformat())
        acct._log(now, "ACCOUNT_STARTED", cash_usd=str(cash))
        return acct

    def _log(self, now: datetime, kind: str, **data: Any) -> None:
        self.events.append({"at_utc": now.isoformat(), "event": kind, **data})

    def equity(self, marks: dict[str, Decimal]) -> Decimal:
        """
        Cash plus what every open position would return if closed now.

        Args:
            marks (dict[str, Decimal]): Mark price per market.

        Returns:
            Decimal: Equity in USD.
        """
        total = self.cash_usd
        for p in self.positions.values():
            total += max(
                remaining_collateral(
                    p.side,
                    p.size_usd,
                    p.collateral_usd,
                    p.entry_price,
                    marks[p.market],
                    self.params.close_fee_bps,
                    p.borrow_fees_usd,
                ),
                Decimal(0),
            )
        return total

    def view(self, marks: dict[str, Decimal]) -> AccountView:
        """Snapshot for the risk checks at the mark price per market (``marks``)."""
        return AccountView(
            free_cash_usd=self.cash_usd,
            equity_usd=self.equity(marks),
            day_start_equity_usd=self.day_start_equity_usd,
            open_markets=frozenset(self.positions),
            gross_size_usd=sum((p.size_usd for p in self.positions.values()), Decimal(0)),
            halted=self.halted,
        )

    def stop_price(self, p: PerpPosition) -> Decimal | None:
        """
        Price at which ``p`` has lost the configured share of its collateral, fees included.

        Args:
            p (PerpPosition): Open position.

        Returns:
            Decimal | None: The stop price, or None when no stop is configured (ADR-038).
            After a take-profit it is the stop the ladder moved to (ADR-045).
        """
        if p.moved_stop is not None:
            return p.moved_stop
        share = self.params.stop_loss_pct_of_collateral
        if share is None:
            return None
        fees = (
            fee_usd(p.size_usd, self.params.open_fee_bps)
            + fee_usd(p.size_usd, self.params.close_fee_bps)
            + p.borrow_fees_usd
        )
        room = max(p.collateral_usd * share / HUNDRED - fees, Decimal(0))
        sign = Decimal(1) if p.side == PerpSide.LONG else Decimal(-1)
        return p.entry_price * (1 - sign * room / p.size_usd)

    def mark(
        self,
        marks: dict[str, Decimal],
        now: datetime,
        opens: dict[str, Decimal] | None = None,
        favorable: dict[str, Decimal] | None = None,
        closes: dict[str, Decimal] | None = None,
    ) -> None:
        """
        Accrue borrow fees, apply stops, liquidate positions past maintenance, roll the day.

        Args:
            marks (dict[str, Decimal]): Mark price per market (the bar's adverse extreme for
                open positions).
            now (datetime): Current time (UTC).
            opens (dict[str, Decimal] | None): The bar's open per market; a stop that the
                open already gapped through fills there instead of at the stop.
            favorable (dict[str, Decimal] | None): The bar's favorable extreme per open
                position; take-profits are checked against it (ADR-045).
            closes (dict[str, Decimal] | None): The bar's close; after a take-profit moves
                the stop, a close past the new stop exits there.
        """
        for m in list(self.positions):
            p = self.positions[m]
            since = p.last_accrual or p.opened_at
            hours = Decimal(int((now - since) / timedelta(seconds=1))) / Decimal(3600)
            if hours > 0:
                fee = p.size_usd * self.params.borrow_rate_pct_per_hour / HUNDRED * hours
                p.borrow_fees_usd += fee.quantize(BORROW_UNIT)
                p.last_accrual = now
            stop = self.stop_price(p)
            sign = Decimal(1) if p.side == PerpSide.LONG else Decimal(-1)
            if stop is not None and (marks[m] - stop) * sign <= 0:
                fill = stop
                o = (opens or {}).get(m)
                if o is not None and (o - stop) * sign < 0:
                    fill = o
                if not self._liquidatable(p, fill):
                    self.close(m, {**marks, m: fill}, now, reason="STOP_LOSS")
                    self.stopped_today.add(m)
                    continue
            if self._liquidatable(p, marks[m]):
                # Reason: conservative paper model, the whole collateral is lost on liquidation.
                self.realized_pnl_usd -= p.collateral_usd
                del self.positions[m]
                self.won_today.discard(m)  # ADR-090
                self._log(
                    now,
                    "LIQUIDATED",
                    market=m,
                    side=p.side.value,
                    mark=str(marks[m]),
                    collateral_lost_usd=str(p.collateral_usd),
                )
                self._rest(m, p.realized_usd - p.collateral_usd, now, now)
                continue
            if favorable is not None and m in favorable:
                self._take_profits(m, favorable[m], (closes or {}).get(m), now)
        today = now.date().isoformat()
        if today != self.day:
            # Reason: ``marks`` holds each open position's adverse extreme of the bar (for
            # stops); the day starts from the bar's close, as the equity log does (ADR-064).
            self.day, self.day_start_equity_usd = today, self.equity({**marks, **(closes or {})})
            self.stopped_today, self.day_halted = set(), False
            self.won_today = set()
            self._log(now, "DAY_ROLLED", day=today, equity_usd=str(self.day_start_equity_usd))

    def _liquidatable(self, p: PerpPosition, px: Decimal) -> bool:
        """Whether ``p`` is past maintenance at price ``px``, close fee and borrow included."""
        fee, floor = self.params.close_fee_bps, self.params.maintenance_bps
        return is_liquidatable(
            p.side, p.size_usd, p.collateral_usd, p.entry_price, px, fee, p.borrow_fees_usd, floor
        )

    def tp_price(self, p: PerpPosition, step: int) -> Decimal | None:
        """
        Price of take-profit ``step`` (0-based) for ``p``, or None without a ladder (ADR-045).

        Args:
            p (PerpPosition): Open position.
            step (int): Ladder step, 0 to 2.

        Returns:
            Decimal | None: Level; R is the distance from entry to the opening stop.
        """
        ladder = self.params.take_profits
        if ladder is None or p.initial_stop is None or step >= len(ladder):
            return None
        if step == 0 and p.chart_tp1 is not None:
            return p.chart_tp1
        sign = Decimal(1) if p.side == PerpSide.LONG else Decimal(-1)
        r = abs(p.entry_price - p.initial_stop)
        return p.entry_price + sign * ladder[step][0] * r

    def _take_profits(
        self, m: str, favorable: Decimal, close: Decimal | None, now: datetime
    ) -> None:
        """
        Fill every take-profit the bar reached and move the stop behind it (ADR-045).

        TP1 moves the stop to breakeven (open and close fees covered), TP2 moves it to TP1,
        TP3 closes the rest. If the bar then closes past the moved stop, the rest exits at
        the close (the order of the bar's high and low is unknown, so assume the worse).

        Args:
            m (str): Market.
            favorable (Decimal): The bar's favorable extreme.
            close (Decimal | None): The bar's close.
            now (datetime): Current time (UTC).
        """
        ladder = self.params.take_profits
        p = self.positions.get(m)
        if p is None or (ladder is None and self.params.breakeven_at_r is None):
            return
        if p.initial_stop is None:
            # Reason: a position opened before the ladder existed gets one from its stop.
            p.initial_stop = self.stop_price(p)
            if p.initial_stop is None:
                return
        sign = Decimal(1) if p.side == PerpSide.LONG else Decimal(-1)
        moved = self._breakeven(p, favorable, now)
        while ladder is not None and p.tps_hit < len(ladder):
            level = self.tp_price(p, p.tps_hit)
            assert level is not None
            if (favorable - level) * sign < 0:
                break
            step = p.tps_hit
            if step == len(ladder) - 1:
                self.close(m, {m: level}, now, reason="TAKE_PROFIT_3")
                self.stopped_today.add(m)
                return
            # Reason: each step closes a share of the opening size; scale it to what is left.
            done = sum((pct for _, pct in ladder[:step]), Decimal(0))
            self._close_part(m, ladder[step][1] / (HUNDRED - done), level, now, step + 1)
            p.tps_hit = step + 1
            fees = (self.params.open_fee_bps + self.params.close_fee_bps) / Decimal(10_000)
            new = p.entry_price * (1 + sign * fees) if step == 0 else self.tp_price(p, step - 1)
            assert new is not None
            old = self.stop_price(p)
            if old is None or (new - old) * sign > 0:
                p.moved_stop = new
        stop = self.stop_price(p)
        locked = p.tps_hit or moved
        if locked and close is not None and stop is not None and (close - stop) * sign <= 0:
            self.close(m, {m: close}, now, reason="STOP_LOSS")
            self.stopped_today.add(m)

    def _breakeven(self, p: PerpPosition, favorable: Decimal, now: datetime) -> bool:
        """
        Move the stop to entry, fees covered, once the trade is ``breakeven_at_r`` up (ADR-079).

        Args:
            p (PerpPosition): Open position with its opening stop known.
            favorable (Decimal): The bar's favorable extreme.
            now (datetime): Current time (UTC).

        Returns:
            bool: True if the stop moved on this bar.
        """
        at_r = self.params.breakeven_at_r
        if at_r is None or p.initial_stop is None or p.tps_hit:
            return False
        sign = Decimal(1) if p.side == PerpSide.LONG else Decimal(-1)
        r = abs(p.entry_price - p.initial_stop)
        if r == 0 or (favorable - p.entry_price) * sign < at_r * r:
            return False
        fees = (self.params.open_fee_bps + self.params.close_fee_bps) / Decimal(10_000)
        new = p.entry_price * (1 + sign * fees)
        old = self.stop_price(p)
        # Reason: a stop only ever moves toward profit (the AI may already have tightened it).
        if old is not None and (new - old) * sign <= 0:
            return False
        p.moved_stop = new
        self._log(
            now, "STOP_TO_BREAKEVEN", market=p.market, side=p.side.value, stop=price_text(new)
        )
        return True

    def _close_part(
        self, market: str, fraction: Decimal, price: Decimal, now: datetime, step: int | str
    ) -> None:
        """
        Close ``fraction`` of an open position at ``price`` (a take-profit, ADR-045).

        Args:
            market (str): Market.
            fraction (Decimal): Share of the current size, between 0 and 1.
            price (Decimal): Fill price.
            now (datetime): Current time (UTC).
            step (int | str): Ladder step (1-based), or "AI" (ADR-059), journaled.
        """
        p = self.positions[market]
        size = (p.size_usd * fraction).quantize(CENT)
        collateral = (p.collateral_usd * fraction).quantize(CENT)
        # Reason: never pay more whole cents than have accrued, so the rest stays >= 0.
        accrued = p.borrow_fees_usd.quantize(CENT, ROUND_DOWN)
        borrow = min((p.borrow_fees_usd * fraction).quantize(CENT), accrued)
        close_fee = fee_usd(size, self.params.close_fee_bps).quantize(CENT)
        pnl = pnl_usd(p.side, size, p.entry_price, price).quantize(CENT)
        returned = max(collateral + pnl - close_fee - borrow, Decimal(0))
        p.size_usd -= size
        p.collateral_usd -= collateral
        p.borrow_fees_usd -= borrow
        p.realized_usd += pnl - close_fee - borrow
        self.cash_usd += returned
        self.fees_paid_usd += close_fee + borrow
        self.realized_pnl_usd += returned - collateral
        self._log(
            now,
            "TAKE_PROFIT",
            market=market,
            side=p.side.value,
            step=step,
            exit=str(price),
            closed_size_usd=str(size),
            remaining_size_usd=str(p.size_usd),
            pnl_usd=str(pnl),
            fees_usd=str(close_fee + borrow),
        )

    def check_day_loss(self, marks: dict[str, Decimal], now: datetime) -> bool:
        """
        Journal ``DAY_HALTED`` once when today's loss reaches the daily loss limit (ADR-038).

        The risk checks already refuse new opens; this records it for one alert a day.

        Args:
            marks (dict[str, Decimal]): Mark prices.
            now (datetime): Current time (UTC).

        Returns:
            bool: True if the limit was reached by this call.
        """
        if self.day_halted or self.day_start_equity_usd <= 0:
            return False
        equity = self.equity(marks)
        loss = self.day_start_equity_usd - equity
        limit = self.day_start_equity_usd * self.params.daily_loss_limit_pct / HUNDRED
        if loss < limit:
            return False
        self.day_halted = True
        self._log(
            now,
            "DAY_HALTED",
            day=self.day,
            loss_usd=str(loss.quantize(CENT)),
            loss_pct=str((loss / self.day_start_equity_usd * HUNDRED).quantize(CENT)),
            limit_pct=str(self.params.daily_loss_limit_pct),
        )
        return True

    def open(
        self, market: str, side: PerpSide, marks: dict[str, Decimal], now: datetime
    ) -> PerpRiskDecision:
        """
        Size and risk-check an open; apply it only if approved.

        Args:
            market (str): Market.
            side (PerpSide): Direction.
            marks (dict[str, Decimal]): Mark prices.
            now (datetime): Current time (UTC).

        Returns:
            PerpRiskDecision: The decision.
        """
        view = self.view(marks)
        move, score = self.daily_moves.get(market), self.confidence.get(market)
        proposal = size_open(self.params, view, market, side, marks[market], move, score)
        decision = check_open(self.params, view, proposal)
        if not decision.approved or decision.proposal is None:
            self._log(
                now, "OPEN_REJECTED", market=market, side=side.value, reasons=decision.reasons
            )
            return decision
        pr = decision.proposal
        open_fee = fee_usd(pr.size_usd, self.params.open_fee_bps).quantize(CENT)
        self.cash_usd -= pr.collateral_usd + open_fee
        self.fees_paid_usd += open_fee
        self.realized_pnl_usd -= open_fee
        pos = PerpPosition(
            market, side, pr.size_usd, pr.collateral_usd, pr.entry_price, now, last_accrual=now
        )
        pos.realized_usd = -open_fee
        if self.params.take_profits is not None or self.params.breakeven_at_r is not None:
            pos.initial_stop = self.stop_price(pos)
        chart_max = self.params.take_profit_1_chart_max_r
        if chart_max is not None and pos.initial_stop is not None and market in self.chart_levels:
            pos.chart_tp1 = chart_take_profit(
                side, pos.entry_price, pos.initial_stop, self.chart_levels[market], chart_max
            )
        self.positions[market] = pos
        sized: dict[str, str] = {}
        if score is not None and self.params.min_collateral_per_position_pct is not None:
            # Reason: only an account that sizes inside a range journals what chose the size.
            sized = {"confidence": f"{score:.4f}", "collateral_pct": str(pr.collateral_pct)}
        self._log(
            now,
            "OPENED",
            market=market,
            side=side.value,
            size_usd=str(pr.size_usd),
            collateral_usd=str(pr.collateral_usd),
            entry=str(pr.entry_price),
            leverage=str(pr.leverage),
            # Reason: cents hide the distance on sub-dollar coins (TRX 0.2848 showed as 0.28,
            # DOGE 0.0548 as 0.05), so reviews misread the liquidation rule (ADR-065).
            liquidation_price=price_text(pr.liquidation_price),
            fee_usd=str(open_fee),
            **sized,
            **self._stop_field(pos),
        )
        return decision

    def _stop_field(self, pos: PerpPosition) -> dict[str, str]:
        """
        The stop a new position opens with, for the ``OPENED`` event (ADR-068).

        Args:
            pos (PerpPosition): The position just opened.

        Returns:
            dict[str, str]: ``{"stop_price": ...}``, or empty when no stop is configured.
        """
        # Reason: reviews only saw stops that the AI moved, so they called every untouched
        # stop "missing" (14 of 21 per-trade reviews, Dec 10-14). Log the one it opens with.
        stop = pos.initial_stop if pos.initial_stop is not None else self.stop_price(pos)
        return {} if stop is None else {"stop_price": price_text(stop)}

    def close(
        self,
        market: str,
        marks: dict[str, Decimal],
        now: datetime,
        reason: str,
        clock: datetime | None = None,
    ) -> bool:
        """
        Close an open position at the mark.

        Args:
            market (str): Market.
            marks (dict[str, Decimal]): Mark prices.
            now (datetime): Current time (UTC).
            reason (str): Why it closes (journaled).
            clock (datetime | None): The decision bar's close when ``now`` is wall time;
                a cooldown is counted from it (ADR-053). Defaults to ``now``.

        Returns:
            bool: True if a position was closed.
        """
        p = self.positions.pop(market, None)
        if p is None:
            return False
        close_fee = fee_usd(p.size_usd, self.params.close_fee_bps).quantize(CENT)
        borrow = p.borrow_fees_usd.quantize(CENT)
        pnl = pnl_usd(p.side, p.size_usd, p.entry_price, marks[market]).quantize(CENT)
        returned = max(p.collateral_usd + pnl - close_fee - borrow, Decimal(0))
        self.cash_usd += returned
        self.fees_paid_usd += close_fee + borrow
        self.realized_pnl_usd += returned - p.collateral_usd
        self._log(
            now,
            "CLOSED",
            market=market,
            side=p.side.value,
            exit=str(marks[market]),
            pnl_usd=str(pnl),
            fees_usd=str(close_fee + borrow),
            reason=reason,
        )
        if (net := p.realized_usd + pnl - close_fee - borrow) > 0:
            self.won_today.add(market)
        else:  # Reason: a re-entry follows the last trade, not an earlier win (ADR-090).
            self.won_today.discard(market)
        self._rest(market, net, clock or now, now)
        return True

    def _rest(self, market: str, net_usd: Decimal, clock: datetime, now: datetime) -> None:
        """Start ``market``'s cooldown when its whole trade lost money after fees (ADR-053)."""
        hours = self.params.cooldown_after_loss_hours
        if hours is None or net_usd >= 0:
            return
        until = clock + timedelta(seconds=int(hours * 3600))
        self.cooldown_until[market] = until
        self._log(now, "COOLDOWN_STARTED", market=market, until_utc=until.isoformat())

    def may_open(self, market: str, clock: datetime) -> bool:
        """
        Whether a new position in ``market`` may be considered now (the risk check follows).

        Args:
            market (str): Market.
            clock (datetime): Decision time in bar time (ADR-053).

        Returns:
            bool: False while one is open, after a stop today, or in a cooldown.
        """
        # Reason: after a stop the trend usually still points the same way, so without the
        # wait the next bar would reopen at once (ADR-038). After a losing trade the market
        # rests; a signal that flips out and back within hours would otherwise re-enter the
        # same bet at once (ADR-053).
        return (
            market not in self.positions
            and market not in self.stopped_today
            and clock >= self.cooldown_until.get(market, clock)
        )

    def apply_signal(
        self,
        market: str,
        target: PerpSide | None,
        marks: dict[str, Decimal],
        now: datetime,
        decided_at: datetime | None = None,
    ) -> None:
        """
        Move toward a strategy's target: long, short, or flat (None).

        An opposite position is closed before a new one is considered.

        Args:
            market (str): Market.
            target (PerpSide | None): Desired direction; None means flat.
            marks (dict[str, Decimal]): Mark prices.
            now (datetime): Current time (UTC).
            decided_at (datetime | None): The decision bar's close when ``now`` is wall
                time; the cooldown is counted in bar time (ADR-053). Defaults to ``now``.
        """
        clock = decided_at or now
        current = self.positions.get(market)
        if current is not None and current.side != target:
            self.close(market, marks, now, reason="SIGNAL_CHANGED", clock=clock)
        if target is None or not self.may_open(market, clock):
            return
        self.cooldown_until.pop(market, None)
        self.open(market, target, marks, now)
