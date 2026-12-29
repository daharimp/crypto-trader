"""Forward paper perps session: long in uptrends, short in downtrends, on live candles (ADR-031).

Paper only. Prices come from an injected public-candle fetcher; nothing here places an
order, holds a key, or talks to a venue. Each cycle processes every newly completed bar the
way the historical replay does:

1. mark open positions against the completed bar's adverse extreme (liquidation), accrue
   the hourly borrow fee, and roll the day;
2. read the signal from closes up to that bar;
3. move toward the signal at the next bar's open (for the newest bar: the latest price).

State is saved after every cycle, so a restart resumes the same account. Events are appended
to a JSON-lines file.
"""

from __future__ import annotations

import json
import os
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

from .account_state import dump_account as _dump_account
from .account_state import iso as _iso
from .account_state import load_account as _load_account
from .account_state import settings_change, settings_record
from .ai_authority import after_orders as steer_after_orders
from .ai_authority import apply_steer
from .ai_authority import guard as authority_guard
from .ai_decisions import AiTradeDecisions, Ask
from .ai_decisions import step as ai_step
from .ai_mode import MODES as AI_MODES
from .ai_mode import saved_mode
from .ai_mode import sync as sync_ai_mode
from .ai_ta import TaAnalyst
from .approval_gate import Gate, ai_reasons, announce, decide_now, expire_old, mid_bar_opens
from .approval_gate import propose as propose_entry
from .approval_gate import tend as tend_approvals
from .approvals import Proposal
from .backtest import Bar, sma_stance
from .chart_levels import swing_levels
from .confidence import confidence_at
from .math import PerpSide, typical_daily_move
from .params import PerpsParams
from .position_check import record_entries
from .reversal import apply_reversals
from .simulator import PaperPerpsAccount
from .turn_exit import apply_turns
from .version_stamp import STAMPED

STATE_VERSION = 1
TIMEFRAMES = {"1h": timedelta(hours=1), "4h": timedelta(hours=4)}
# Seconds the exchange gets to publish a bar after it closes, before the session reads it.
SETTLE_SECONDS = 90
NOTIFY = {
    "OPENED",
    "CLOSED",
    "LIQUIDATED",
    "DAY_HALTED",
    "TAKE_PROFIT",
    "SETTINGS_CHANGED",
    "APPROVAL_FAILED",  # ADR-088
    "AI_MODE_CHANGED",  # ADR-106
    "AI_AUTHORITY_REVOKED",
}

# (symbol, timeframe) -> [[open_time_ms, open, high, low, close, volume], ...] oldest first;
# the last row is the still-forming candle.
CandleFetcher = Callable[[str, str], list[list[float]]]
# Closes up to the decision bar -> long, short, or None (flat).
Signal = Callable[[list[Decimal]], PerpSide | None]


def _bar(r: list[float]) -> Bar:
    """One fetched row as a Bar (volume 0 when the row has none)."""
    o, h, lo, c = (Decimal(str(x)) for x in r[1:5])
    vol = Decimal(str(r[5])) if len(r) > 5 and r[5] is not None else Decimal(0)
    return Bar(datetime.fromtimestamp(r[0] / 1000, tz=UTC), o, h, lo, c, vol)


class SessionStateError(RuntimeError):
    """The saved state cannot be used (wrong version or a different configuration)."""


def default_signal(closes: list[Decimal]) -> PerpSide | None:
    """The replay's baseline: long while SMA 20 is above SMA 50, short while below."""
    return sma_stance(closes, 20, 50)


def describe(event: dict[str, Any]) -> str:
    """
    One plain-language line for an account event (used for phone alerts).

    Args:
        event (dict[str, Any]): An entry of ``PaperPerpsAccount.events``.

    Returns:
        str: Summary.
    """
    kind, m, side = event["event"], event.get("market"), event.get("side")
    if kind == "OPENED":
        return (
            f"opened {side} {m} at {event.get('leverage', '?')}x: ${event['size_usd']} position "
            f"on ${event['collateral_usd']} collateral at {event['entry']}; "
            f"liquidation near {event['liquidation_price']}"
        )
    if kind == "CLOSED":
        return (
            f"closed {side} {m} at {event['exit']}: "
            f"${event['pnl_usd']} before ${event['fees_usd']} fees"
        )
    if kind == "TAKE_PROFIT":
        return (
            f"take-profit {event['step']} on {side} {m} at {event['exit']}: closed "
            f"${event['closed_size_usd']} (${event['pnl_usd']} before ${event['fees_usd']} fees), "
            f"${event['remaining_size_usd']} still open"
            # Reason: a ladder step moves the stop; an AI bank only when its own line says so.
            f"{'' if event['step'] == 'AI' else '; stop moved up'}"
        )
    if kind == "DAY_HALTED":
        return (
            f"BAD DAY: down ${event['loss_usd']} ({event['loss_pct']}%) since the start of the "
            f"UTC day, past the {event['limit_pct']}% limit. No new positions until 00:00 UTC; "
            "stop and analyze for the rest of the day"
        )
    if kind == "LIQUIDATED":
        return (
            f"LIQUIDATED {side} {m} at {event['mark']}: "
            f"lost ${event['collateral_lost_usd']} collateral"
        )
    if kind == "AI_DECISION":
        verbs = {"take_profit": f"take {event.get('close_pct')}% profit", "close": "exit now"}
        stop = str(event["stop_price"]) if event.get("stop_price") else ""
        if stop and event["action"] == "take_profit":
            why = event.get("stop_refused")
            moved = f" and move the stop to {stop}" if event.get("stop_moved") else ""
            stop = f" (stop not moved to {stop}: {why})" if why else moved
        elif stop:
            stop = f" to {stop}"
        return (
            f"AI on {m}: {verbs.get(event['action'], event['action'].replace('_', ' '))}{stop}; "
            f"{event.get('reason') or 'no reason given'}"
        )
    if kind == "APPROVAL_FAILED":
        return f"approval files not writable, so no trade was proposed or opened: {event['error']}"
    if kind == "AI_MODE_CHANGED":
        return (
            f"AI mode is now {event['new']} (was {event['old']}"
            f"{', pulled back' if event.get('was_pulled_back') else ''}), your choice: "
            f"{AI_MODES[event['new']]}. The comparison with its rules-only copy starts again"
        )
    if kind == "AI_AUTHORITY_REVOKED":
        now = "rules (changes nothing)" if event["ai_now"] == "shadow" else "limited"
        return (
            f"AI PULLED BACK to {now}: {event['own_return_pct']}% against "
            f"{event['shadow_return_pct']}% for its rules-only copy, past the "
            f"{event['max_lag_pts']}-point limit. Turn it back on in Telegram with: "
            f"{event.get('turn_on', '/ai')}"
        )
    if kind == "SETTINGS_CHANGED":
        changed = event.get("changed")
        what = "this run did not record its earlier values"
        if changed is not None:
            off = "not set"
            what = "; ".join(
                f"{k} from {off if v['from'] is None else v['from']} "
                f"to {off if v['to'] is None else v['to']}"
                for k, v in changed.items()
            )
        return (
            f"settings changed, version {event['from_version']} to {event['to_version']}: "
            f"{what or 'no value changed'}. The run continues; nothing is reset"
        )
    return str(kind)


@dataclass
class PerpsSession:
    """One forward paper account driven by a signal on public candles."""

    params: PerpsParams
    fetch: CandleFetcher
    state_path: Path
    events_path: Path
    notify: Callable[[str], Any] = lambda text: None
    halted: Callable[[], bool] = lambda: False
    signal: Signal = default_signal
    signal_name: str = "sma_stance_20_50"
    timeframe: str = "4h"
    # Optional (ADR-040): read the signal and the volatility from completed candles of this
    # longer timeframe plus the latest price, while deciding, marking and stopping every
    # ``timeframe`` bar. Kraken's free feed holds 720 candles, one short of 30 days of 1h
    # bars, so an hourly sweep takes its 30-day trend from 4h candles.
    trend_timeframe: str | None = None
    symbols: dict[str, str] = field(default_factory=dict)
    acct: PaperPerpsAccount | None = None
    meta: dict[str, Any] = field(default_factory=dict)
    # Optional (ADR-041): one JSON line per processed bar with the account's equity, so an
    # archived run keeps its full equity curve, not only the day-change points.
    equity_path: Path | None = None
    # Seconds to wait after a bar closes before reading it: the exchange needs a moment to
    # publish it, and an account that reads many markets waits longer so that its requests
    # do not land in the same second as the other accounts' (ADR-051).
    settle_seconds: int = SETTLE_SECONDS
    # ADR-059: the AI step (asked once per new bar when ``params.ai_decisions`` is set). The
    # account name picks its daily request budget. Without ``ai_ask`` the rules run alone.
    ai_ask: Ask | None = None
    ai_cfg: AiTradeDecisions | None = None
    ai_ta: TaAnalyst | None = None  # ADR-083: the panel's technical analyst
    account: str = "main"
    # ADR-106: ``data/approvals``, where the owner's AI mode for this account is stored. None
    # (the rules-only copies, replays) never reads one.
    ai_mode_root: Path | None = None
    ai_mode_config: Path | None = None  # ``configs/ai_modes.yaml``: a choice made on a card
    # ADR-088: one-tap approval. New entries on the newest bar become proposals the user takes
    # or skips; ``approval_notify`` gets each new one with its rundown.
    approval: Gate | None = None
    approval_notify: Callable[[Proposal, str], None] | None = None
    # A one-off ``--once`` run never tends proposals, so it makes none (it trades nothing new).
    once: bool = False
    # ADR-105: code and AI version labels added to each ``STAMPED`` event (replays leave it empty).
    stamp: dict[str, str] = field(default_factory=dict)
    # Whether this session has a run on disk (loaded or saved); see ``_save``.
    _on_disk: bool = field(default=False, init=False, repr=False)

    def __post_init__(self) -> None:
        """Validate the timeframe, default the symbols, and load any saved state."""
        if self.timeframe not in TIMEFRAMES:
            raise ValueError(f"timeframe must be one of {sorted(TIMEFRAMES)}")
        if self.trend_timeframe is not None and (
            self.trend_timeframe not in TIMEFRAMES
            or TIMEFRAMES[self.trend_timeframe] <= TIMEFRAMES[self.timeframe]
        ):
            raise ValueError("trend_timeframe must be a longer timeframe than timeframe")
        if not 0 <= self.settle_seconds < TIMEFRAMES[self.timeframe] / timedelta(seconds=1):
            raise ValueError("settle_seconds must be shorter than one bar")
        if not self.symbols:
            self.symbols = {m: f"{m}/USD" for m in self.params.markets}
        if self.state_path.exists():
            self._load()

    # --- persistence ---------------------------------------------------------------------
    def _load(self) -> None:
        try:
            d = json.loads(self.state_path.read_text(encoding="utf-8"))
            if d["state_version"] != STATE_VERSION:
                raise SessionStateError(f"state version {d['state_version']} is not supported")
            meta = d["meta"]
            same = (
                meta["signal"],
                meta["timeframe"],
                meta["markets"],
                meta.get("trend_timeframe"),
            ) == (
                self.signal_name,
                self.timeframe,
                sorted(self.params.markets),
                self.trend_timeframe,
            )
            if not same:
                raise SessionStateError(
                    "saved perps session used a different signal, timeframe, or market list; "
                    "archive it with `trader perps paper reset --reason ...` to start a new one"
                )
            self.acct, self.meta = _load_account(self.params, d["account"]), meta
            self._on_disk = True
        except (ValueError, KeyError, TypeError) as exc:
            raise SessionStateError(f"unreadable perps session state: {exc}") from exc

    def _guard_archived(self) -> None:
        if self._on_disk and not self.state_path.exists():
            # Reason: the run was archived (or moved aside) while this process still held it
            # in memory; writing it back, or appending its events to the new run's log,
            # would silently resurrect the old run (ADR-041).
            raise SessionStateError(
                f"{self.state_path} was archived or moved while the session ran; "
                "restart the account to begin the new run"
            )

    def _save(self) -> None:
        assert self.acct is not None
        self._guard_archived()
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        data = {
            "state_version": STATE_VERSION,
            "meta": self.meta,
            "account": _dump_account(self.acct),
        }
        tmp = self.state_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=1, sort_keys=True), encoding="utf-8")
        # Reason: replace is atomic, so a crash never leaves a half-written state file.
        os.replace(tmp, self.state_path)
        self._on_disk = True

    def _flush_events(self) -> list[dict[str, Any]]:
        assert self.acct is not None
        events, self.acct.events = self.acct.events, []
        for e in events:
            if e["event"] in STAMPED:
                e.update(self.stamp)
        if events:
            self.events_path.parent.mkdir(parents=True, exist_ok=True)
            with self.events_path.open("a", encoding="utf-8") as f:
                for e in events:
                    f.write(json.dumps(e, sort_keys=True) + "\n")
        return events

    def _append_equity(self, points: list[dict[str, Any]]) -> None:
        if self.equity_path is None or not points:
            return
        self.equity_path.parent.mkdir(parents=True, exist_ok=True)
        with self.equity_path.open("a", encoding="utf-8") as f:
            for p in points:
                f.write(json.dumps(p, sort_keys=True) + "\n")

    # --- one cycle -----------------------------------------------------------------------
    def due(self, now: datetime) -> bool:
        """
        Whether a new bar should have closed since the last one processed.

        Args:
            now (datetime): Wall time (UTC).

        Returns:
            bool: True on the first run, or once the next bar has closed (plus
            ``settle_seconds``, 90 by default, for the exchange to publish it).
        """
        last = self.meta.get("last_bar")
        if last is None:
            return True
        closes_at = datetime.fromisoformat(last) + 2 * TIMEFRAMES[self.timeframe]
        return now >= closes_at + timedelta(seconds=self.settle_seconds)

    def _bars(self, timeframe: str | None = None) -> dict[str, list[Bar]]:
        out: dict[str, list[Bar]] = {}
        for market, symbol in self.symbols.items():
            rows = self.fetch(symbol, timeframe or self.timeframe)
            if len(rows) < 2:
                raise ValueError(f"{market}: no completed candles")
            out[market] = [_bar(r) for r in rows]
        return out

    def _trend_view(
        self, candles: list[Bar], decided_at: datetime, latest: Decimal
    ) -> tuple[list[Decimal], Decimal | None]:
        """
        Closes for the signal and the typical daily move, from the trend timeframe.

        Args:
            candles (list[Bar]): Trend-timeframe candles of one market (last one forming).
            decided_at (datetime): Close time of the decision bar.
            latest (Decimal): The decision bar's close.

        Returns:
            tuple[list[Decimal], Decimal | None]: Completed trend closes up to the decision,
            plus ``latest`` when the decision falls inside a trend candle; and the move.
        """
        assert self.trend_timeframe is not None
        span = TIMEFRAMES[self.trend_timeframe]
        done = [b for b in candles if b.open_time_utc + span <= decided_at]
        closes = [b.close for b in done]
        move = typical_daily_move(closes, round(timedelta(days=1) / span))
        # Reason: at a trend-candle boundary its close already is the latest price.
        if not done or done[-1].open_time_utc + span != decided_at:
            closes = [*closes, latest]
        return closes, move

    def _signal_closes(self, closes: list[Decimal], decided_at: datetime) -> list[Decimal]:
        """
        The closes the signal reads: without the forming trend candle under ADR-091.

        Args:
            closes (list[Decimal]): Output of ``_trend_view``, or the account's own closes.
            decided_at (datetime): Close time of the decision bar.

        Returns:
            list[Decimal]: ``closes``, less the last one while a trend candle is forming.
        """
        if self.trend_timeframe is None or self.params.trend_read is None:
            return closes
        # Reason: when a trend candle closes, the hourly close is its close, even if the
        # exchange has not published that candle yet, so it is read at once.
        forming = decided_at.timestamp() % TIMEFRAMES[self.trend_timeframe].total_seconds()
        return closes[:-1] if forming else closes

    def cycle(self, now: datetime) -> list[dict[str, Any]]:
        """
        Process every completed bar not yet seen and return the new account events.

        Args:
            now (datetime): Wall time (UTC).

        Returns:
            list[dict[str, Any]]: Events from this cycle (empty when no new bar closed).

        Raises:
            ValueError: If a market returns no completed candles.
            SessionStateError: If the run was archived while this session held it (ADR-041).
        """
        self._guard_archived()
        bars = self._bars()
        trend = self._bars(self.trend_timeframe) if self.trend_timeframe else None
        # ADR-054: an account that sizes inside a range also reads 4h and daily candles.
        ranged = self.params.min_collateral_per_position_pct is not None
        four = bars if self.timeframe == "4h" else trend if self.trend_timeframe == "4h" else None
        charted = self.params.take_profit_1_chart_max_r is not None  # ADR-079
        four = four or (self._bars("4h") if ranged or charted else None)
        longer = (four, self._bars("1d")) if ranged and four else None
        step = TIMEFRAMES[self.timeframe]
        by_time = {m: {b.open_time_utc: b for b in bs} for m, bs in bars.items()}
        # Reason: the last row of each market is the forming candle, so it is not "completed".
        done = sorted(set.intersection(*(set(list(d)[:-1]) for d in by_time.values())))
        if not done:
            return []
        first = self.acct is None
        if self.acct is None:
            self.acct = PaperPerpsAccount.start(self.params, now)
            self.meta = {
                "signal": self.signal_name,
                "timeframe": self.timeframe,
                "trend_timeframe": self.trend_timeframe,
                "markets": sorted(self.params.markets),
                "config_version": self.params.version,
                "settings": settings_record(self.params),
                "started_at": _iso(now),
                "start_equity_usd": str(self.acct.cash_usd),
                "peak_equity_usd": str(self.acct.cash_usd),
                "max_drawdown_pct": "0",
                "cycles": 0,
                "last_bar": None,
            }
            new = done[-1:]
        else:
            last = datetime.fromisoformat(self.meta["last_bar"])
            new = [t for t in done if t > last]
            # Reason: a run continues under changed settings, so the change goes into its
            # own history (ADR-056); only with a cycle that saves, so it is written once.
            if new and (change := settings_change(self.meta, self.params)) is not None:
                self.acct._log(now, "SETTINGS_CHANGED", **change)
        acct = self.acct
        if self.approval is not None and new:
            expire_old(
                self.approval, acct, self.meta, new[-1], now
            )  # ADR-088: a new bar decides afresh
        sync_ai_mode(  # ADR-106
            acct, self.meta, self.account, self.ai_mode_root, now, bool(new), self.ai_mode_config
        )
        # ADR-087: full AI authority is pulled back when it trails its rules-only copy.
        authority_guard(acct, self.meta, self.account, self.state_path.parent, now)
        equity_points: list[dict[str, Any]] = []
        for t in new:
            closes_at = t + step
            row = {m: by_time[m][t] for m in bars}
            if not first:
                # ADR-088: a trade a tap opened mid-bar did not live through the bar's earlier
                # extremes or its open, so that bar marks it at its close only.
                late = mid_bar_opens(self.meta, t)
                adverse = {
                    m: (row[m].close if m in late else row[m].low if p.side == PerpSide.LONG
                        else row[m].high)
                    for m, p in acct.positions.items()
                }  # fmt: skip
                favorable = {
                    m: (row[m].close if m in late else row[m].high if p.side == PerpSide.LONG
                        else row[m].low)
                    for m, p in acct.positions.items()
                }  # fmt: skip
                acct.mark(
                    {**{m: b.close for m, b in row.items()}, **adverse},
                    closes_at,
                    opens={m: b.open for m, b in row.items() if m not in late},
                    favorable=favorable,
                    closes={m: b.close for m, b in row.items()},
                )
            newest = t == done[-1]
            # Reason: a decision at this bar's close fills at the next bar's open; for the
            # newest bar that next bar is still forming, so its latest price is the fill.
            fills = {
                m: (bars[m][-1].close if newest else by_time[m][closes_at].open)
                for m in bars
                if newest or closes_at in by_time[m]
            }
            if len(fills) == len(bars):
                acct.halted = self.halted()
                # Reason: events carry the time the fill happens; a cooldown is counted
                # from the candle's close instead, as in the replays (ADR-053).
                at = now if newest else closes_at
                per_day = round(timedelta(days=1) / step)
                targets: dict[str, PerpSide | None] = {}
                views: dict[str, list[Decimal]] = {}
                for m in bars:
                    closes = [b.close for b in bars[m] if b.open_time_utc <= t]
                    move = typical_daily_move(closes, per_day)
                    if trend is not None:
                        closes, move = self._trend_view(trend[m], closes_at, row[m].close)
                    if move is None:
                        acct.daily_moves.pop(m, None)
                    else:
                        acct.daily_moves[m] = move
                    # Reason: the AI's trend averages (views) must be the ones the rule read.
                    closes = self._signal_closes(closes, closes_at)
                    targets[m] = self.signal(closes)
                    views[m] = closes
                trends = dict(targets)
                flips = apply_reversals(acct, self.meta, targets, views, at)
                done_bars = {m: [b for b in bars[m] if b.open_time_utc <= t] for m in bars}
                # ADR-089: a confirmed turn exits; the turn side opens small on a later setup.
                turned = apply_turns(
                    acct, self.meta, targets, trends, done_bars, set(flips), _iso(t), at
                )
                flips |= turned
                if charted and four:  # Reason: TP1 at a chart level known by this close.
                    acct.chart_levels = {m: swing_levels(four[m], closes_at) for m in bars}
                skipped: set[str] = set()
                # Reason: acct.params, so a pullback to shadow (ADR-089) takes effect here.
                if newest and self.ai_ask and self.ai_cfg and acct.params.ai_decisions:
                    skipped = ai_step(
                        acct, self.ai_ask, self.ai_cfg, acct.params.ai_decisions, self.account,
                        targets, fills, done_bars, views, self.timeframe, at, closes_at,
                        self.meta, self.ai_ta,
                    )  # fmt: skip
                # ADR-087: a side the AI chose (flip/open) holds until its trade ends.
                steered = apply_steer(acct, self.meta, targets, at)
                gate = self.approval
                whys = ai_reasons(acct.events) if gate is not None else {}
                proposed_steers: dict[str, Any] = {}
                skipped -= steered
                # Reason: every market's signal is read before any position moves, so
                # the score of one can count how many of the others agree (ADR-054).
                acct.confidence = {}
                for m, side in targets.items():
                    held = acct.positions.get(m)
                    if longer and side is not None and (held is None or held.side != side):
                        rest = [s for o, s in targets.items() if o != m]
                        score = confidence_at(closes_at, side, rest, longer[0][m], longer[1][m])
                        acct.confidence[m] = score
                    if m in flips:  # Reason: a reversal posts the smallest size (ADR-077).
                        acct.confidence[m] = Decimal(0)
                    if m in skipped:
                        # Reason: the AI skipped this entry (ADR-059); a flip still closes.
                        if held is not None and held.side != side:
                            acct.close(m, fills, at, reason="SIGNAL_CHANGED", clock=closes_at)
                        continue
                    if (
                        gate is not None
                        and side is not None
                        and (held is None or held.side != side)
                    ):
                        # ADR-088: closing never waits; the new entry waits for a tap.
                        if held is not None:
                            acct.close(m, fills, at, reason="SIGNAL_CHANGED", clock=closes_at)
                        if newest and not self.once and acct.may_open(m, closes_at):
                            src = (
                                "ai_open" if m in steered else "turn" if m in turned
                                else "flip" if m in flips else "rule"
                            )  # fmt: skip
                            if propose_entry(
                                gate, acct, self.account, m, side, fills, at, closes_at, step,
                                src, whys.get((m, side.value)),
                            ) and m in steered:  # fmt: skip
                                proposed_steers[m] = self.meta["ai_steer"].pop(m)
                        continue
                    acct.apply_signal(m, side, fills, at, closes_at)
                if steered:
                    steer_after_orders(acct, self.meta, at)
                if proposed_steers:
                    # Reason: an AI open waiting for a tap is neither opened nor refused yet.
                    self.meta.setdefault("ai_steer", {}).update(proposed_steers)
                if gate is not None and gate.made and gate.wait_minutes() == 0:
                    # Owner, 2026-12-18: no wait; the confidence rule decides at once.
                    decide_now(gate, acct, self.meta, fills, at)
                record_entries(acct, self.meta, done_bars)  # ADR-089: for the AI's re-checks
                acct.check_day_loss(fills, at)
                equity = acct.equity(fills)
                peak = max(Decimal(self.meta["peak_equity_usd"]), equity)
                drop = (peak - equity) / peak * 100 if peak > 0 else Decimal(0)
                self.meta.update(
                    equity_usd=str(equity.quantize(Decimal("0.01"))),
                    peak_equity_usd=str(peak),
                    max_drawdown_pct=str(
                        max(Decimal(self.meta["max_drawdown_pct"]), drop).quantize(Decimal("0.01"))
                    ),
                    marks={m: str(v) for m, v in fills.items()},
                )
                equity_points.append(
                    {
                        "at_utc": _iso(closes_at),
                        "equity_usd": self.meta["equity_usd"],
                        "peak_equity_usd": str(peak),
                    }
                )
            self.meta["last_bar"] = _iso(t)
            self.meta["cycles"] += 1
            first = False
        if not new:
            return []
        # Reason: a copy cycling in this process is already on this bar; compare again now.
        authority_guard(acct, self.meta, self.account, self.state_path.parent, now)
        self.meta["last_cycle_utc"] = _iso(now)
        events = self._flush_events()
        self._save()
        self._append_equity(equity_points)
        for e in events:
            if e["event"] in NOTIFY or (e["event"] == "AI_DECISION" and e.get("applied")):
                self.notify(describe(e))
        if self.approval is not None and (self.approval.made or self.approval.decided):
            announce(self.approval, self.approval_notify, self.notify)  # ADR-088
        return events

    def _latest(self, markets: set[str]) -> dict[str, Decimal]:
        """Latest price of ``markets`` from the forming candle (only those, to spare the feed)."""
        tf = self.timeframe
        return {
            m: _bar(rows[-1]).close
            for m in sorted(markets)
            if m in self.symbols and (rows := self.fetch(self.symbols[m], tf))
        }

    def tend(self, now: datetime) -> list[Proposal]:
        """
        Decide due proposals between bars (ADR-088); call about every minute.

        Reads the latest price of every market only while a proposal is pending. Never raises
        for a price failure: a proposal without a price waits, then is dropped at its expiry.

        Args:
            now (datetime): Wall time (UTC).

        Returns:
            list[Proposal]: Proposals decided now.
        """
        gate = self.approval
        if gate is None or self.acct is None or not gate.store.load()[0]:
            return []
        self._guard_archived()
        prices: dict[str, Decimal] | None
        try:
            prices = self._latest(
                {p.market for p in gate.store.load()[0]} | set(self.acct.positions)
            )
        except Exception:  # noqa: BLE001 - no price: nothing fills, the wait still ends
            prices = None
        done = tend_approvals(gate, self.acct, self.meta, prices, now, self.halted())
        if not done:
            return []
        events = self._flush_events()
        self._save()
        for e in events:
            if e["event"] in NOTIFY:
                self.notify(describe(e))
        for p in done:
            if p.outcome not in ("taken", "auto_taken"):
                self.notify(f"{p.side} {p.market} proposal {p.outcome} {p.note}".strip())
        return done


def read_status(state_path: Path) -> dict[str, Any] | None:
    """
    Read-only summary of a saved session for the CLI and the dashboard.

    Args:
        state_path (Path): Session state file.

    Returns:
        dict[str, Any] | None: Summary, or None when no session has run.
    """
    if not state_path.exists():
        return None
    d = json.loads(state_path.read_text(encoding="utf-8"))
    meta, acct = d["meta"], d["account"]
    return {
        "signal": meta["signal"],
        "timeframe": meta["timeframe"],
        "trend_timeframe": meta.get("trend_timeframe"),
        "started_at": meta["started_at"],
        "last_bar": meta["last_bar"],
        "last_cycle_utc": meta.get("last_cycle_utc"),
        "cycles": meta["cycles"],
        "start_equity_usd": meta["start_equity_usd"],
        "equity_usd": meta.get("equity_usd", acct["cash_usd"]),
        "max_drawdown_pct": meta["max_drawdown_pct"],
        "ai_mode": saved_mode(meta),  # ADR-106: the true mode, after any pull-back
        "fees_paid_usd": acct["fees_paid_usd"],
        "positions": [
            {
                "market": m,
                **{k: p[k] for k in ("side", "size_usd", "collateral_usd", "entry_price")},
            }
            for m, p in acct["positions"].items()
        ],
    }
