"""The AI technical analyst on the panel (ADR-083). Paper only, advisory.

Code computes a menu of indicators for every coin (``ta_menu``: RSI, ATR, ADX, MACD, EMAs,
Bollinger, rolling and daily VWAP, volume profile, swing levels, range, order-book depth and
liquidity walls, funding, open interest). A free model picks which indicators matter in the
market of the moment, says why, and gives a read per coin: regime, bias, conviction, levels.
It may also ask for different look-backs next time from fixed choices (``ta_menu.Tuning``),
so the facts adapt while code still computes every one of them.

Modes (``ai_trade_decisions.panel.ta_analyst.mode`` in ``configs/assistant.yaml``):

* ``off``: nothing runs.
* ``shadow``: the read is made, journaled (``TA_READ``) and graded, but no other model sees it.
* ``advise``: the read is also handed to the decider, challenger and orchestrator as advisory
  ``ta_read``. Their calls still go through ``ai_decisions.apply``, which allows only calls
  that lower or keep risk: the analyst can never open a trade, size one, or widen a stop.

Every read is graded like the other AI calls (ADR-060): after the same follow window, the
coin's move is measured in ATRs (scaled by the square root of the bars waited). A long or
short bias is right when price moved its way by a quarter of that unit, wrong when it moved
the other way; a neutral bias is right when price stayed within half a unit and wrong past
one. Each chosen indicator inherits the verdict, so the analyst's track record shows which
indicators have been worth reading lately.
"""

from __future__ import annotations

import json
import math
import os
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from . import ta_menu
from .ai_ta_grades import grade, grade_due, safe_grade_due, track_record
from .backtest import Bar
from .simulator import PaperPerpsAccount

MAX_PENDING = 300
__all__ = ["grade", "grade_due", "safe_grade_due", "track_record"]
# The analyst runs only while the account has used less than this share of its daily budget.
BUDGET_SHARE = 0.8
INTEL_MAX_AGE = timedelta(hours=3)

# (system, payload, models, schema) -> (answer or None, model, requests made, why skipped)
RawAsk = Callable[[str, dict[str, Any], list[str], type[BaseModel]], tuple[Any, str, int, str]]
# (now) -> coin -> intel figures, or None
NumbersRead = Callable[[datetime], dict[str, dict[str, Any]] | None]


class TaSettings(BaseModel):
    """``ai_trade_decisions.panel.ta_analyst`` (model settings, not risk values)."""

    model_config = ConfigDict(extra="forbid")

    mode: Literal["off", "shadow", "advise"] = "off"
    models: list[str] = Field(default_factory=list, max_length=3)
    # Read every new bar, not only when the decider is asked (more graded reads, more calls).
    every_bar: bool = False


class IndicatorPick(BaseModel):
    """One indicator the analyst leans on, and why."""

    name: str = Field(max_length=40)
    why: str = Field(default="", max_length=200)


class CoinRead(BaseModel):
    """The analyst's read of one coin (lenient: a bad level becomes null, not a lost answer)."""

    market: str
    regime: str = Field(default="unknown", max_length=40)
    indicators: list[IndicatorPick] = Field(default_factory=list, max_length=8)
    bias: Literal["long", "short", "neutral"] = "neutral"
    conviction: int = Field(default=0, ge=0, le=3)
    support: float | None = None
    resistance: float | None = None
    read: str = Field(default="", max_length=600)

    @field_validator("support", "resistance", mode="before")
    @classmethod
    def _positive_or_none(cls, v: Any) -> float | None:
        try:
            x = float(v)
        except (TypeError, ValueError):
            return None
        return x if x > 0 and math.isfinite(x) else None

    @field_validator("conviction", mode="before")
    @classmethod
    def _clamp(cls, v: Any) -> int:
        try:
            return max(0, min(3, int(v)))
        except (TypeError, ValueError):
            return 0


class TaAnswer(BaseModel):
    """Every read of one request, and the look-backs wanted next time."""

    reads: list[CoinRead] = Field(default_factory=list, max_length=40)
    tuning: ta_menu.Tuning | None = None
    tuning_why: str = Field(default="", max_length=300)


TA_SYSTEM = """You are the TECHNICAL ANALYST on a paper crypto trading panel (no real money).
Code has computed a `menu` of indicators per coin from completed candles of the bot's
timeframe (distances are in ATRs from the price, + above, - below), plus order-book and
derivatives figures from Hyperliquid: depth within 2%, book imbalance, the biggest resting
bid/ask clusters as `liquidity_walls`, funding, open interest, crowding. Candle volume comes
from the bot's candle source. A null figure is unavailable: never guess it.

Your job is to judge WHICH indicators matter in this market right now, not to use them all.
Trending markets reward trend-strength and pullback tools (ADX, EMA distance, VWAP holds,
MACD); ranges reward mean-reversion tools (RSI extremes, Bollinger %B, value-area edges,
swing levels); thin or crowded markets make liquidity walls, funding and open interest
matter more. For every coin give: the regime (trending_up, trending_down, ranging,
breakout, choppy or quiet), the 2-5 indicators you lean on (by their menu key) and why, a
bias (long, short or neutral), conviction 0-3, the nearest support and resistance prices
you trust, and a short read. Be honest: conviction 0 or neutral when the picture is mixed.

`your_track_record`, when present, grades your past reads and the indicators you chose
against what price did next: lean on the indicators that have been right lately and drop
the ones that keep being wrong. `tuning` holds the look-backs used now; you may ask for
others from `tuning_choices` if the market calls for faster or slower reads, with a
one-line reason. Your read is advisory: code never lets it open, size or widen a trade."""


@dataclass
class TaResult:
    """One analyst run."""

    reads: dict[str, dict[str, Any]] | None
    menu: dict[str, dict[str, Any]]
    model: str
    calls_made: int
    why: str
    tuning: dict[str, Any] = field(default_factory=dict)


# (bars, timeframe, bar_open, now, track record) -> result
TaAnalyst = Callable[
    [dict[str, list[Bar]], str, datetime, datetime, dict[str, Any] | None], TaResult
]


def intel_numbers(root: Path) -> NumbersRead:
    """Reader of every coin's full intel figures (walls included) when fresh (ADR-073)."""

    def read(now: datetime) -> dict[str, dict[str, Any]] | None:
        try:
            path = root / "state" / "market-intel.json"
            snap = json.loads(path.read_text(encoding="utf-8"))
            if now - datetime.fromisoformat(str(snap["as_of_utc"])) > INTEL_MAX_AGE:
                return None
            return {c: v for c, v in snap.get("coins", {}).items() if isinstance(v, dict)}
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            return None

    return read


def _load(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    # Reason: every account runs in its own container on the shared volume; a temp name per
    # process keeps two writers from clobbering each other's half-written file.
    tmp = path.with_name(f"{path.stem}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp")
    tmp.write_text(json.dumps(data, sort_keys=True), encoding="utf-8")
    tmp.replace(path)


def _valid_reads(raw_reads: Any) -> dict[str, dict[str, Any]]:
    """Cached reads that still fit ``CoinRead``; anything else is a cache miss."""
    out: dict[str, dict[str, Any]] = {}
    if not isinstance(raw_reads, dict):
        return out
    for m, r in raw_reads.items():
        try:
            out[str(m)] = CoinRead.model_validate(r).model_dump()
        except ValidationError:
            continue
    return out


def make_analyst(raw: RawAsk, cfg: TaSettings, numbers: NumbersRead, cache_dir: Path) -> TaAnalyst:
    """
    The analyst: one request per new bar and timeframe, cached and shared by every account.

    Args:
        raw (RawAsk): Model client.
        cfg (TaSettings): Analyst settings.
        numbers (NumbersRead): Intel figures per coin.
        cache_dir (Path): Where ``ai-ta-<timeframe>.json`` lives (reads and look-backs).

    Returns:
        TaAnalyst: The analyst.
    """

    def run(
        bars: dict[str, list[Bar]],
        timeframe: str,
        bar_open: datetime,
        now: datetime,
        record: dict[str, Any] | None,
    ) -> TaResult:
        path = cache_dir / f"ai-ta-{timeframe}.json"
        cache = _load(path)
        saved_tuning = cache.get("tuning")
        try:
            tuning = (
                ta_menu.Tuning(**saved_tuning)
                if isinstance(saved_tuning, dict)
                else ta_menu.Tuning()
            )
        except ValueError:
            tuning = ta_menu.Tuning()
        menu = ta_menu.build(bars, tuning, numbers(now))
        tun = tuning.model_dump()
        if not menu:
            return TaResult(None, menu, "", 0, "too few bars for the menu", tun)
        same_bar = cache.get("bar") == bar_open.isoformat()
        reads = _valid_reads(cache.get("reads")) if same_bar else {}
        missing = [m for m in menu if m not in reads]
        if not missing:
            return TaResult(
                {m: reads[m] for m in menu}, menu, str(cache.get("model", "cached")), 0, "", tun
            )
        body: dict[str, Any] = {
            "timeframe": timeframe,
            # Reason: on a partial hit (another account read some coins this bar) only the
            # missing coins are asked about.
            "menu": {m: menu[m] for m in missing},
            "tuning": tun,
            "tuning_choices": ta_menu.CHOICES,
        }
        if record is not None:
            body["your_track_record"] = record
        try:
            answer, model, n, why = raw(TA_SYSTEM, body, cfg.models, TaAnswer)
        except Exception as exc:  # noqa: BLE001 - a failed request is one spent request
            return TaResult(None, menu, "?", 1, f"{type(exc).__name__}: {str(exc)[:200]}", tun)
        if answer is None:
            return TaResult(None, menu, model, n, why or "no answer", tun)
        fresh = {r.market: r.model_dump() for r in answer.reads if r.market in missing}
        if not fresh:
            return TaResult(None, menu, model, n, "answer named none of the coins", tun)
        new_tuning = answer.tuning.model_dump() if answer.tuning is not None else tun
        try:
            # Reason: re-read just before writing so reads another account saved meanwhile
            # for this bar are kept, not overwritten.
            latest = _load(path)
            kept = (
                _valid_reads(latest.get("reads"))
                if latest.get("bar") == bar_open.isoformat()
                else {}
            )
            _save(
                path,
                {
                    "bar": bar_open.isoformat(),
                    "reads": {**kept, **reads, **fresh},
                    "model": model,
                    "tuning": new_tuning,
                    "tuning_why": answer.tuning_why if new_tuning != tun else "",
                    "as_of_utc": now.astimezone(UTC).isoformat(),
                },
            )
        except OSError:
            pass  # Reason: an unsaved cache only costs a repeat request next time.
        merged = {**reads, **fresh}
        return TaResult({m: merged[m] for m in menu if m in merged}, menu, model, n, "", tun)

    return run


def for_panel(result: TaResult) -> dict[str, Any]:
    """The compact advisory ``ta_read`` handed to the panel in ``advise`` mode."""
    keep = ("regime", "bias", "conviction", "support", "resistance", "read")
    return {
        "reads": {
            m: {
                **{k: r.get(k) for k in keep},
                "indicators": [
                    i["name"]
                    for i in r.get("indicators") or []
                    if isinstance(i, dict) and "name" in i
                ],
            }
            for m, r in (result.reads or {}).items()
        },
        "note": (
            "Advisory technical read from the panel's TA analyst. It may support banking "
            "profit, tightening a stop toward a level it trusts, or skipping an entry that runs "
            "into resistance; it never justifies a bigger position or a looser stop."
        ),
    }


def journal(
    acct: PaperPerpsAccount,
    meta: dict[str, Any],
    result: TaResult,
    mode: str,
    bars: dict[str, list[Bar]],
    now: datetime,
) -> None:
    """Journal each read (``TA_READ``) and keep it pending for its grade."""
    pending = meta.setdefault("ta_pending", [])
    for m, r in (result.reads or {}).items():
        menu = result.menu.get(m, {})
        names = [
            i["name"] for i in r.get("indicators") or [] if isinstance(i, dict) and "name" in i
        ]
        acct._log(
            now,
            "TA_READ",
            market=m,
            mode=mode,
            model=result.model,
            regime=r.get("regime"),
            bias=r.get("bias"),
            conviction=r.get("conviction"),
            indicators=names,
            unknown_indicators=[n for n in names if n not in menu],
            support=r.get("support"),
            resistance=r.get("resistance"),
            read=r.get("read", ""),
            price=menu.get("price"),
            atr=menu.get("atr"),
            tuning=result.tuning,
        )
        if menu.get("price") and menu.get("atr") and bars.get(m):
            pending.append(
                {
                    "bar": bars[m][-1].open_time_utc.isoformat(),
                    "market": m,
                    "bias": r.get("bias"),
                    "regime": r.get("regime"),
                    "conviction": r.get("conviction"),
                    "indicators": names,
                    "price": menu["price"],
                    "atr": menu["atr"],
                }
            )
    del pending[:-MAX_PENDING]


def step(
    acct: PaperPerpsAccount,
    analyst: TaAnalyst,
    mode: str,
    meta: dict[str, Any],
    bars: dict[str, list[Bar]],
    follow_bars: int,
    timeframe: str,
    now: datetime,
) -> tuple[dict[str, Any] | None, int]:
    """
    Run the analyst once and journal its reads (grading happens in ``ai_decisions.step``).

    Args:
        acct (PaperPerpsAccount): The account (events are journaled into it).
        analyst (TaAnalyst): The analyst.
        mode (str): ``shadow`` or ``advise`` (anything else does nothing).
        meta (dict[str, Any]): The session's saved facts.
        bars (dict[str, list[Bar]]): Completed bars per market.
        follow_bars (int): Bars a read waits before it is graded.
        timeframe (str): The account's timeframe.
        now (datetime): Event time.

    Returns:
        tuple: The advisory ``ta_read`` for the panel (``advise`` only, else None), and the
        requests made. Any failure journals ``TA_READ_SKIPPED`` and returns no read.
    """
    opens = [series[-1].open_time_utc for series in bars.values() if series]
    if mode not in ("shadow", "advise") or not opens:
        return None, 0
    calls = 0
    try:
        record = track_record(meta, follow_bars, timeframe)
        result = analyst(bars, timeframe, max(opens), now, record)
        calls = result.calls_made
        if result.reads is None:
            acct._log(now, "TA_READ_SKIPPED", reason=result.why, model=result.model)
            return None, calls
        journal(acct, meta, result, mode, bars, now)
        return (for_panel(result) if mode == "advise" else None), calls
    except Exception as exc:  # noqa: BLE001 - the analyst is advisory, never a blocker
        acct._log(now, "TA_READ_SKIPPED", reason=f"{type(exc).__name__}: {str(exc)[:200]}")
        return None, calls
