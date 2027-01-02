"""AI decisions on Moonbot's trades (ADR-078). PAPER ONLY: simulated money, no wallet.

Owner, 2026-12-16: the AI should act on the meme coin bots too. A free model looks at Moonbot's
open positions (at most every ``every_min`` minutes) and at each coin just before it is bought,
and may answer, per coin:

* positions: ``hold`` | ``close`` (exit at the next snapshot) | ``take_profit`` (sell
  ``close_pct`` of what is left at the next snapshot) | ``tighten_stop`` (``stop_price`` between
  the current stop and the price);
* the entry about to fill: ``hold`` (let it buy) | ``skip``.

Deterministic code has the last word (CLAUDE.md): only calls that lower or keep risk apply. The
model can never buy a coin the rules do not pick, choose a size, widen or remove a stop, or
touch the take-profit ladder. Any failure (no key, outage, bad answer, budget used up) means no
call: Moonbot runs on its rules alone. ``shadow`` mode asks and journals but changes nothing.

Moonbot rebuilds its run by replaying recorder events, so every answer is saved in a ledger
(``data/state/moonbot[-x]-ai.jsonl``) under the event that asked it. A replay applies the saved
answers at the same events and never asks again, so a restart reaches the same state.

Each call is graded ``grade_min`` minutes later from the coin's own snapshots, and the model
sees its record: a close, bank or skip is right when the price then fell 5% or more (or the coin
rugged), a hold when it rose 5% or more. A tightened stop that the price never reached cost
nothing, so it is neutral; once reached it is right if the price is still at or below the stop
at grading time and wrong if it recovered 5% or more above the asking price (as the perps bots
grade it, ADR-078 amendment of 2026-12-17).
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

if TYPE_CHECKING:
    from trader.meme.moonbot import Moonbot, _Pool

MODES = ("off", "shadow", "act")
# Reason: a meme coin moves several percent between snapshots; a stop closer than this to the
# price would fire on noise, which is the AI cutting a trade, not protecting it.
MIN_STOP_GAP = 0.03
GRADE_MOVE = 0.05
# ADR-089: the AI only shadows once its graded calls cost more than this share of the
# starting balance (the same 5 points the perps accounts allow against their rules copy).
MAX_AI_COST_PCT = 5.0


class MemeAiSettings(BaseModel):
    """``meme_ai_decisions`` in ``configs/assistant.yaml``: model settings, not risk values."""

    model_config = ConfigDict(extra="forbid")

    # Empty: use ``ai_trade_decisions.models``.
    models: list[str] = Field(default_factory=list, max_length=3)
    # Per Moonbot account ("main", "500"): off | shadow | act.
    mode: dict[str, Literal["off", "shadow", "act"]] = Field(default_factory=dict)
    every_min: dict[str, int] = Field(default_factory=dict)
    daily_call_budget: dict[str, int] = Field(default_factory=dict)
    entry_veto: bool = True
    grade_min: int = Field(default=60, ge=5, le=1440)
    # Ask only about events this fresh (wall clock), never about a backlog after downtime.
    max_age_min: float = Field(default=10, gt=0, le=120)


class MemeCall(BaseModel):
    """The model's answer for one coin."""

    pool: str
    action: Literal["hold", "close", "take_profit", "tighten_stop", "skip"]
    close_pct: float | None = Field(default=None, ge=10, le=100)
    stop_price: float | None = Field(default=None, gt=0)
    reason: str = Field(default="", max_length=400)


class MemeAnswer(BaseModel):
    """Every call of one request."""

    calls: list[MemeCall] = Field(default_factory=list, max_length=20)


# (system prompt, payload) -> (answer or None, model, requests made, why skipped)
Ask = Callable[[str, dict[str, Any]], tuple[MemeAnswer | None, str, int, str]]

SYSTEM = """You manage the exits and entries of a PAPER Solana meme coin account (simulated
money). Fixed rules pick coins on a market score (volume, buy pressure, liquidity depth, VWAP,
momentum) after safety checks; every position has a stop, a take-profit ladder (sell half at
TP1, a quarter at TP2, then trail) and a time stop. Meme coins often rug: the liquidity is
pulled and the position is worth nothing. A rug is the biggest loss this account takes; most
of the profit comes from a few coins that run 2-5x.

For every coin in `positions` answer one call: hold | close (exit at the next price) |
take_profit (close_pct 10-100 of what is left) | tighten_stop (stop_price between the current
stop and the price). For the coin in `entry` (the rules are about to buy it) answer hold (let
it buy) or skip. You cannot buy anything else, size a trade, widen a stop or change the
ladder; such calls are ignored.

Warning signs of a rug or a dump: liquidity falling from its peak, sells outnumbering buys,
volume fading after a spike, price far above VWAP, a young pool with thin liquidity, holders
concentrated, insiders. Signs of a healthy runner: liquidity growing, buys leading, price above
a rising VWAP. Give a short concrete reason from the numbers. Do not cut a healthy runner for
no reason, and do not skip entries without a sign.
If `your_track_record` is present, it grades your own past calls against what the price did
next: lean toward the kinds of call that have been right and away from those that have not."""


def account_key(account: str) -> str:
    """Settings key of a Moonbot account: ``main`` or the account name."""
    return account or "main"


@dataclass
class Advisor:
    """Asks the model live and replays saved answers; the engine never sees the difference."""

    mode: str
    ask: Ask | None
    ledger_path: Path
    budget: int
    every_min: int
    entry_veto: bool
    max_age_min: float
    clock: Callable[[], datetime] = field(default=lambda: datetime.now(UTC))
    live: bool = False
    say: Callable[[str], None] = field(default=lambda line: None)
    # ADR-089: when the account fell behind its rules-only copy; from then on it only shadows.
    act_until: str | None = None
    _saved: dict[tuple[str, str, str], dict[str, Any]] = field(default_factory=dict)
    _last_positions: datetime | None = None
    _day: str = ""
    _calls: int = 0

    def __post_init__(self) -> None:
        """Load the saved answers."""
        if self.ledger_path.exists():
            for line in self.ledger_path.read_text(encoding="utf-8").splitlines():
                try:
                    e = json.loads(line)
                except json.JSONDecodeError:
                    continue  # Reason: a half-written last line after a crash
                self._saved[(e["kind"], e["ts"], e["pool"])] = e
                if e["kind"] == "calls_used":
                    self._day, self._calls = e["day"], int(e["calls"])

    def acting(self, ts: str) -> bool:
        """Whether a call made at ``ts`` is applied (``act`` and before any pullback)."""
        return self.mode == "act" and (self.act_until is None or _ts(ts) < _ts(self.act_until))

    def consult(
        self, kind: str, ts: str, pool: str, body: Callable[[], dict[str, Any]]
    ) -> tuple[list[MemeCall], str] | None:
        """
        The calls for this event: saved ones, or a live answer when one is due.

        Args:
            kind (str): ``positions`` or ``entry``.
            ts (str): The asking event's time.
            pool (str): The asking event's pool.
            body (Callable[[], dict[str, Any]]): Builds the facts, only when the model is asked.

        Returns:
            tuple[list[MemeCall], str] | None: Calls and the model, or None (rules alone).
        """
        when = _ts(ts)
        saved = self._saved.get((kind, ts, pool))
        if saved is not None:
            if kind == "positions":
                self._last_positions = when
            try:
                replayed = MemeAnswer.model_validate({"calls": saved["calls"]})
            except ValidationError:
                return None
            return replayed.calls, str(saved.get("model", "?"))
        if not self.live or self.mode == "off" or self.ask is None:
            return None
        if kind == "entry" and not self.entry_veto:
            return None
        if kind == "positions" and self._last_positions is not None:
            if (when - self._last_positions).total_seconds() < self.every_min * 60:
                return None
        now = self.clock()
        if (now - when).total_seconds() > self.max_age_min * 60:
            return None
        day = now.date().isoformat()
        if day != self._day:
            self._day, self._calls = day, 0
        if self._calls >= self.budget:
            return None
        if kind == "positions":
            self._last_positions = when
        try:
            answer, model, n, why = self.ask(SYSTEM, body())
        except Exception as exc:  # noqa: BLE001 - the rules keep running whatever the model does
            answer, model, n, why = None, "?", 1, f"{type(exc).__name__}: {str(exc)[:200]}"
        self._calls += max(n, 1)
        self._write({"kind": "calls_used", "ts": ts, "pool": "", "day": day, "calls": self._calls})
        if answer is None:
            self.say(f"AI skipped ({kind}): {why[:160]}")
            return None
        entry = {
            "kind": kind,
            "ts": ts,
            "pool": pool,
            "model": model,
            "calls": [c.model_dump(mode="json") for c in answer.calls],
        }
        self._saved[(kind, ts, pool)] = entry
        self._write(entry)
        return answer.calls, model

    def _write(self, entry: dict[str, Any]) -> None:
        self.ledger_path.parent.mkdir(parents=True, exist_ok=True)
        with self.ledger_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, separators=(",", ":")) + "\n")


def _ts(value: Any) -> datetime:
    return datetime.fromisoformat(str(value).replace("Z", "+00:00"))


def _r(x: Any, digits: int = 4) -> Any:
    return float(f"{x:.{digits}g}") if isinstance(x, (int, float)) else x


def _pct(x: Any) -> str | None:
    """
    A percentage with its sign, like ``0.74%``; None when unknown.

    Reason: sent as a bare 0.74, the model read the top-10 holders' share as 74% in some
    answers and 0.74% in others, for the same coin (ADR-112).
    """
    return f"{round(x, 4):.10g}%" if isinstance(x, (int, float)) else None


def market_view(pool: _Pool) -> dict[str, Any]:
    """The market facts of one coin, from its latest snapshot and safety read."""
    e, s = pool.sig.last, pool.safety or {}
    vwap = pool.sig.vwap()
    return {
        "token": pool.token,
        "price": _r(pool.price),
        "vwap": _r(vwap),
        "liquidity_usd": _r(pool.liquidity),
        "peak_liquidity_usd": _r(pool.peak_liquidity),
        "volume_5m_usd": _r(e.get("volume_m5_usd")),
        "volume_1h_usd": _r(e.get("volume_h1_usd")),
        "buys_5m": e.get("buys_m5"),
        "sells_5m": e.get("sells_m5"),
        "buys_1h": e.get("buys_h1"),
        "sells_1h": e.get("sells_h1"),
        "change_5m_pct": _pct(e.get("change_m5_pct")),
        "change_1h_pct": _pct(e.get("change_h1_pct")),
        "top10_holders_pct": _pct(s.get("top10_pct_ex_pools")),
        "insider_networks": s.get("insider_networks"),
        "x_account": bool(e.get("x_linked")),
    }


def _position_view(bot: Moonbot, addr: str, now: datetime) -> dict[str, Any]:
    pos, pool = bot.positions[addr], bot.pools[addr]
    price = pool.price or 0.0
    return {
        "pool": addr,
        **market_view(pool),
        "minutes_held": round((now - _ts(pos.opened)).total_seconds() / 60),
        "entry_price": _r(pos.entry_price),
        "pnl_pct": _pct(round((price / pos.entry_price - 1) * 100, 1)) if pos.entry_price else None,
        "best_price": _r(pos.peak_price),
        "stop_price": _r(pos.stop_price),
        "ladder_steps_done": pos.stage,
        "times_you_banked": pos.ai_banks,
        "left_pct_of_opening_size": _pct(round(pos.tokens / pos.tokens_at_open * 100)),
    }


def track_record(bot: Moonbot) -> dict[str, dict[str, int]] | None:
    """Right / wrong / neutral counts per action of the graded calls."""
    out: dict[str, dict[str, int]] = {}
    for g in bot.ai_graded:
        row = out.setdefault(g["action"], {"right": 0, "wrong": 0, "neutral": 0})
        row[g["verdict"]] += 1
    return out or None


def _decision(
    bot: Moonbot, addr: str, now: str, kind: str, c: MemeCall, model: str
) -> dict[str, Any]:
    pool = bot.pools[addr]
    row = {
        "type": "AI_DECISION",
        "ts": now,
        "pool": addr,
        "token": pool.token,
        "kind": kind,
        "action": c.action,
        "applied": False,
        "price": pool.price,
        "model": model,
        "reason": c.reason,
    }
    bot.ai_pending.append(
        {"pool": addr, "ts": now, "action": c.action, "price": pool.price, "kind": kind}
    )
    return row


def review_positions(bot: Moonbot, trigger: str, now: str) -> list[dict[str, Any]]:
    """Ask about (or replay the answer for) the open positions; apply what is allowed."""
    adv = bot.advisor
    if adv is None or not bot.positions:
        return []
    # Reason: a position that filled on this very snapshot has nothing new to review.
    if all(p.opened == now for p in bot.positions.values()):
        return []
    when = _ts(now)

    def body() -> dict[str, Any]:
        return {
            "positions": [_position_view(bot, a, when) for a in bot.positions],
            "your_track_record": track_record(bot),
        }

    got = adv.consult("positions", now, trigger, body)
    if got is None:
        return []
    calls, model = got
    rows: list[dict[str, Any]] = []
    for c in calls:
        pos = bot.positions.get(c.pool)
        if pos is None:
            continue  # Reason: not a held coin (or it closed since); nothing to apply
        row = _decision(bot, c.pool, now, "position", c, model)
        price = bot.pools[c.pool].price or 0.0
        refused = None
        if c.action in ("hold", "skip"):
            row["action"] = "hold"
        elif c.action == "close":
            if adv.acting(now):
                pos.exit_reason = pos.exit_reason or "ai_exit"
        elif c.action == "take_profit":
            if c.close_pct is None:
                refused = "take_profit needs close_pct"
            elif adv.acting(now):
                pos.pending_sell_pct = c.close_pct
        elif c.action == "tighten_stop":
            sp = c.stop_price
            if sp is None or sp <= pos.stop_price:
                refused = "a stop may only move up"
            elif sp >= price * (1 - MIN_STOP_GAP):
                refused = f"stop within {MIN_STOP_GAP:.0%} of the price"
            elif adv.acting(now):
                pos.stop_price = sp
            row["stop_price"] = sp
            if refused is None:
                bot.ai_pending[-1]["stop_price"] = sp
        row["applied"] = adv.acting(now) and refused is None and row["action"] != "hold"
        if refused:
            row["refused"] = refused
        if row["applied"]:
            bot.ai_counts[c.action] = bot.ai_counts.get(c.action, 0) + 1
            if c.action in ("close", "take_profit"):
                share = 1.0 if c.action == "close" else (c.close_pct or 0) / 100
                bot.ai_pending[-1]["usd"] = pos.tokens * price * share  # ADR-089 cost tally
        rows.append(row)
    return rows


def review_entry(bot: Moonbot, addr: str, now: str, signal: dict[str, Any]) -> list[dict[str, Any]]:
    """Ask about (or replay the answer for) a coin about to be bought; a skip drops it."""
    adv, pool = bot.advisor, bot.pools[addr]
    if adv is None:
        return []

    def body() -> dict[str, Any]:
        entry = {
            "pool": addr,
            **market_view(pool),
            "score": signal.get("score"),
            "checks_passed": signal.get("checks"),
        }
        return {"entry": entry, "your_track_record": track_record(bot)}

    got = adv.consult("entry", now, addr, body)
    if got is None:
        return []
    calls, model = got
    c = next((x for x in calls if x.pool == addr), None)
    if c is None:
        return []
    row = _decision(bot, addr, now, "entry", c, model)
    if c.action != "skip":
        row["action"] = "hold"
        return [row]
    row["applied"] = adv.acting(now)
    if row["applied"]:
        bot.ai_counts["skip"] = bot.ai_counts.get("skip", 0) + 1
        bot.ai_pending[-1]["usd"] = bot.equity() * bot.size_pct(signal.get("score")) / 100
        pool.pending = None
        pool.traded = True  # Reason: a skipped coin is not offered again this run
    return [row]


def _grade_tighten(p: dict[str, Any], price: float | None, rugged: bool, up: bool) -> str:
    """Neutral if the new stop was never reached; else right if it saved money, wrong if not."""
    stop = float(p["stop_price"])
    low = min(p.get("low") or p["price"] or stop, price or stop)
    if not rugged and low > stop:
        return "neutral"
    if rugged or (price is not None and price <= stop):
        return "right"
    return "wrong" if up else "neutral"


def grade_due(bot: Moonbot, addr: str, now: str, rugged: bool) -> list[dict[str, Any]]:
    """Grade this coin's calls that are ``grade_min`` old, from its latest snapshot."""
    if bot.advisor is None or not bot.ai_pending:
        return []
    wait = bot.ai_grade_min * 60
    price = bot.pools[addr].price
    rows, keep = [], []
    for p in bot.ai_pending:
        if p["pool"] == addr and price:
            # Reason: a tightened stop is judged on whether the price reached it, not only on
            # where the price ended up, so keep the lowest price seen since the call.
            p["low"] = min(p.get("low") or price, price)
        if p["pool"] != addr or (_ts(now) - _ts(p["ts"])).total_seconds() < wait:
            keep.append(p)
            continue
        if rugged:
            move = -1.0
        elif price and p["price"]:
            move = price / p["price"] - 1
        else:
            keep.append(p)
            continue
        down, up = move <= -GRADE_MOVE, move >= GRADE_MOVE
        if p["action"] == "hold":
            verdict = "right" if up else "wrong" if down else "neutral"
        elif p["action"] == "tighten_stop" and p.get("stop_price") is not None:
            verdict = _grade_tighten(p, price, rugged, up)
        else:
            verdict = "right" if down else "wrong" if up else "neutral"
        g = {"action": p["action"], "verdict": verdict}
        bot.ai_graded.append(g)
        if p.get("usd"):
            # Reason: an applied exit or skip gives up what the coin did next: a rise after
            # selling (or skipping) cost money, a fall saved it (ADR-089).
            bot.ai_cost_usd += move * p["usd"]
        rows.append(
            {
                "type": "AI_DECISION_GRADED",
                "ts": now,
                "pool": addr,
                "token": bot.pools[addr].token,
                "asked": p["ts"],
                "kind": p["kind"],
                "move_after_pct": round(move * 100, 1),
                **g,
            }
        )
    bot.ai_pending = keep
    rows += _pull_back_if_behind(bot, now)
    return rows


def _pull_back_if_behind(bot: Moonbot, now: str) -> list[dict[str, Any]]:
    """
    Switch the AI to shadow for the rest of the run once its applied calls cost too much.

    The cost is worked out from the graded calls alone, so a replay of the run reaches the
    same moment and no extra state is saved (ADR-089).
    """
    adv = bot.advisor
    if adv is None or adv.mode != "act" or adv.act_until is not None:
        return []
    start = float(bot.p.starting_balance_usd)
    cost_pct = bot.ai_cost_usd / start * 100 if start > 0 else 0.0
    if cost_pct < MAX_AI_COST_PCT:
        return []
    adv.act_until = now
    return [
        {
            "type": "AI_AUTHORITY_REVOKED",
            "ts": now,
            "ai_cost_usd": round(bot.ai_cost_usd, 2),
            "ai_cost_pct_of_start": round(cost_pct, 2),
            "max_cost_pct": MAX_AI_COST_PCT,
            "ai_now": "shadow",
        }
    ]
