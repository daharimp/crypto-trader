"""Daily spend cap for paid OpenRouter models (ADR-086).

The owner approved paid models (Claude Haiku for trade calls, Gemini Flash-Lite for the
high-volume reads) through the existing OpenRouter key, about $15-30 a month. Every model
request in every container goes through ``FreeReviewer.ask``, which asks this guard first:
while today's spend (UTC day) is under the cap, the full model list is sent; once it reaches
the cap, only the ``:free`` models in the list are sent, and a list with none skips the
request (the bots then run on their rules alone, as on any AI failure).

The cost of each answer comes from OpenRouter's ``usage.cost`` (USD, included in every
chat-completions reply). When a reply has no cost, it is estimated from the token counts and
the configured prices, and a paid model with no configured price is charged at the
conservative default, so a missing number can only make the cap bite early, never late.

The ledger is one JSON file under ``data/state/`` shared by every container through the data
volume, written under a file lock. Nothing here edits a setting or places an order.
"""

from __future__ import annotations

import fcntl
import json
import os
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

LEDGER_NAME = "ai-spend.json"
KEEP_DAYS = 31


class PaidAiSettings(BaseModel):
    """``paid_ai`` in ``configs/assistant.yaml`` (spend settings, not risk values)."""

    model_config = ConfigDict(extra="forbid")

    # Reason: off (no cap, no ledger) keeps an older assistant.yaml working unchanged.
    enabled: bool = False
    daily_spend_cap_usd: float = Field(default=1.0, ge=0, le=20)
    # USD per million tokens [input, output], used only when a reply carries no cost.
    prices_usd_per_mtok: dict[str, tuple[float, float]] = Field(default_factory=dict)
    default_usd_per_mtok: tuple[float, float] = (3.0, 15.0)


def is_free(model: str) -> bool:
    """True for an OpenRouter free model id (``...:free``)."""
    return model.endswith(":free")


def _today(now: datetime) -> str:
    return now.astimezone(UTC).date().isoformat()


@dataclass
class SpendGuard:
    """The shared daily ledger and cap for paid model requests."""

    path: Path
    cfg: PaidAiSettings
    now: Callable[[], datetime] = field(default=lambda: datetime.now(UTC))
    # Reason: this process's own spend today, so the cap still holds in this container when
    # the shared ledger cannot be read or written.
    _local: dict[str, float] = field(default_factory=dict)

    @contextmanager
    def _locked(self) -> Iterator[None]:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with open(self.path.with_suffix(".lock"), "a+", encoding="utf-8") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(lock, fcntl.LOCK_UN)

    def _read(self) -> dict[str, Any]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {"days": {}}
        if not isinstance(data, dict) or not isinstance(data.get("days"), dict):
            return {"days": {}}
        return data

    def spent_today(self) -> float:
        """USD spent on paid models today (UTC): the ledger, or this process's own if higher."""
        today = _today(self.now())
        local = self._local.get(today, 0.0)
        try:
            day = self._read()["days"].get(today) or {}
            return max(float(day.get("usd") or 0.0), local)
        except (AttributeError, TypeError, ValueError):
            return local

    def allowed(self, models: list[str]) -> tuple[list[str], str]:
        """
        The models a request may use now.

        Args:
            models (list[str]): The configured list, tried in order.

        Returns:
            tuple[list[str], str]: The full list while under the cap; past it, only the free
            models (possibly none) and a note saying why.
        """
        if not self.cfg.enabled:
            return list(models), ""
        spent = self.spent_today()
        if spent < self.cfg.daily_spend_cap_usd:
            return list(models), ""
        free = [m for m in models if is_free(m)]
        why = f"daily AI spend cap ${self.cfg.daily_spend_cap_usd:.2f} reached (${spent:.2f})"
        return free, why

    def cost_of(self, model: str, resp: dict[str, Any]) -> float:
        """USD cost of one reply: OpenRouter's ``usage.cost``, else an estimate."""
        usage = resp.get("usage") or {}
        cost = usage.get("cost")
        if isinstance(cost, int | float) and cost >= 0:
            return float(cost)
        if is_free(model):
            return 0.0
        p_in, p_out = self.cfg.prices_usd_per_mtok.get(model, self.cfg.default_usd_per_mtok)
        tokens_in = float(usage.get("prompt_tokens") or 0)
        tokens_out = float(usage.get("completion_tokens") or 0)
        if not tokens_in and not tokens_out:
            # Reason: no numbers at all; charge a typical request so the cap still counts it.
            tokens_in, tokens_out = 8000.0, 1500.0
        return (tokens_in * p_in + tokens_out * p_out) / 1_000_000

    def record(self, model: str, resp: dict[str, Any]) -> float:
        """
        Add one reply's cost to today's ledger.

        Args:
            model (str): The model that answered (as OpenRouter reports it).
            resp (dict[str, Any]): The raw reply.

        Returns:
            float: The cost recorded, in USD.
        """
        if not self.cfg.enabled:
            return 0.0
        try:
            cost = self.cost_of(model, resp)
        except (AttributeError, TypeError, ValueError):
            cost = self.cost_of(model, {})
        today = _today(self.now())
        self._local = {today: self._local.get(today, 0.0) + cost}
        try:
            self._write(model, cost)
        except Exception:  # noqa: BLE001 - a ledger problem must never lose a paid answer
            pass
        return cost

    def _write(self, model: str, cost: float) -> None:
        with self._locked():
            data = self._read()
            days: dict[str, Any] = data["days"]
            day = days.get(_today(self.now()))
            if (
                not isinstance(day, dict)
                or not isinstance(day.get("by_model", {}), dict)
                or not isinstance(day.get("usd", 0.0), int | float)
            ):
                day = days[_today(self.now())] = {"usd": 0.0, "calls": 0, "by_model": {}}
            day["usd"] = round(float(day.get("usd", 0.0)) + cost, 6)
            day["calls"] = int(day.get("calls", 0)) + 1
            per = day.setdefault("by_model", {}).setdefault(model, {"usd": 0.0, "calls": 0})
            per["usd"] = round(float(per["usd"]) + cost, 6)
            per["calls"] = int(per["calls"]) + 1
            for old in sorted(days)[:-KEEP_DAYS]:
                del days[old]
            data["cap_usd"] = self.cfg.daily_spend_cap_usd
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(data, sort_keys=True, indent=1), encoding="utf-8")
            os.replace(tmp, self.path)


def guard_for(cfg: PaidAiSettings, data_root: Path) -> SpendGuard | None:
    """The shared guard when ``paid_ai`` is enabled; otherwise None."""
    return SpendGuard(data_root / "state" / LEDGER_NAME, cfg) if cfg.enabled else None
