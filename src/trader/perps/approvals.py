"""One-tap trade approval for a paper perps account (ADR-088, owner 2026-12-17). Paper only.

Owner, 2026-12-17 19:58 UTC: the same logic that makes the trade decisions proposes each new
trade, and the user decides "in the touch of a button, based on a quick rundown" whether to
take it. On an account with approval on, every new entry (the trend rule's, a reversal flip,
or a full-authority AI open) becomes a *proposal* instead of an order. Closing, take-profits
and stop moves never wait for a tap: they only lower risk.

A proposal is decided by the first of:

* the user's tap: ``take`` opens it at the price then (if the price has not run off), ``skip``
  drops it;
* the price running more than ``max_drift_r`` stop-distances away from the proposed entry
  (the setup is gone): dropped;
* the wait ending (``wait_minutes``, always shorter than a bar; the user's ``/wait`` changes
  it, and 0 decides in the same cycle). Owner, 2026-12-17 20:00 UTC:
  "let ai take it if confidence level is at a certain level which user can adjust": it opens
  when the AI's confidence (0-100) is at least the threshold, else it is dropped.

The code still sizes every trade and gives it the account's stop and ladder; a tap can only
take or skip, never resize, widen or remove a stop.

Files under ``data/approvals/`` (the approval page may write only the last two):

* ``<account>.json``: written by the bot only. ``{"account", "settings", "pending",
  "recent"}``; each proposal is a ``Proposal`` as a dict.
* ``answers/<account>/<id>.json``: ``{"action": "take"|"skip", "token", "at"}``, one per tap.
* ``settings/<account>.json``: the user's ``auto_take_min_confidence`` (0-101) and
  ``wait_minutes`` (0-240), each optional; ``ai`` is the AI mode of ``ai_mode`` (ADR-106).
"""

from __future__ import annotations

import base64
import hmac
import json
import os
import threading
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import yaml

ACTIONS = ("take", "skip")
# Reason: the page and the Telegram reader are threads of one process and share the file.
_SETTINGS_LOCK = threading.Lock()
RECENT = 40  # decided proposals kept in the file for the page
# Owner, 2026-12-18 04:47 UTC: "i should be able to adjust how long it waits or if it waits at
# all". 0 = no wait: the owner is told and the confidence rule decides at once. The account's
# bar length caps it further (a proposal never outlives its bar).
MAX_WAIT = 240
# Outcomes. ``taken``/``skipped``: the user's tap. ``auto_taken``/``auto_skipped``: the wait
# ended and the confidence rule decided. ``drifted``: price ran off. ``stale``: the bar it was
# made for has passed, or the coin is no longer open to a new trade. ``refused``: the risk
# check refused the open when it was taken.
OUTCOMES = ("taken", "skipped", "auto_taken", "auto_skipped", "drifted", "stale", "refused")


@dataclass(frozen=True)
class ApprovalSettings:
    """How one account waits for a tap (``configs/approvals.yaml``)."""

    wait_minutes: int
    auto_take_min_confidence: int
    max_drift_r: Decimal

    def __post_init__(self) -> None:
        """Fail closed on values that would make no sense."""
        if not 0 <= self.wait_minutes <= MAX_WAIT:
            raise ValueError(f"wait_minutes must be 0-{MAX_WAIT} (0: no wait)")
        if not 0 <= self.auto_take_min_confidence <= 101:
            raise ValueError("auto_take_min_confidence must be 0-101 (101: never auto-take)")
        if not Decimal(0) < self.max_drift_r <= Decimal(2):
            raise ValueError("max_drift_r must be above 0 and at most 2")


def load_settings(path: Path, account: str) -> ApprovalSettings | None:
    """
    An account's approval settings, or None when approval is off for it.

    Args:
        path (Path): ``configs/approvals.yaml``.
        account (str): Account name.

    Returns:
        ApprovalSettings | None: Settings, or None if the file or the account is absent.

    Raises:
        ValueError: If the account's entry is malformed (fail closed).
    """
    if not path.exists():
        return None
    raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    entry = (raw.get("accounts") or {}).get(account)
    if entry is None:
        return None
    try:
        return ApprovalSettings(
            wait_minutes=int(entry["wait_minutes"]),
            auto_take_min_confidence=int(entry["auto_take_min_confidence"]),
            max_drift_r=Decimal(str(entry["max_drift_r"])),
        )
    except (KeyError, TypeError, ArithmeticError) as exc:
        raise ValueError(f"approvals.yaml entry for {account} is malformed: {exc}") from exc


@dataclass
class Proposal:
    """One proposed entry waiting for (or decided by) the user."""

    id: str
    account: str
    market: str
    side: str
    created_at: str
    expires_at: str
    bar_close: str
    price: str
    token: str
    # How the trade would open now (a dry run of the account's own sizing and stop).
    size_usd: str | None = None
    collateral_usd: str | None = None
    leverage: str | None = None
    stop_price: str | None = None
    take_profits: list[str] = field(default_factory=list)
    risk_usd: str | None = None
    # Why: 0-100, from the AI's call, else the setup score; and its words.
    confidence: int | None = None
    confidence_source: str | None = None
    setup_score: str | None = None
    source: str = "rule"  # rule | flip | ai_open
    reason: str = ""
    challenge: str = ""
    # Decision.
    outcome: str | None = None
    decided_at: str | None = None
    fill_price: str | None = None
    note: str = ""


def new_id(market: str, now: datetime) -> str:
    """A short id that is unique per account and safe as a file name."""
    return f"{now:%Y%m%dT%H%M%S}-{market}-{os.urandom(2).hex()}"


def new_token() -> str:
    """The secret an answer must carry, so only the page or notification that got it can tap."""
    return base64.urlsafe_b64encode(os.urandom(12)).decode()


class ApprovalStore:
    """The files of one account under ``data/approvals``."""

    def __init__(self, root: Path, account: str) -> None:
        """
        Args:
            root (Path): ``data/approvals``.
            account (str): Account name.
        """
        self.root, self.account = root, account
        self.path = root / f"{account}.json"
        self.answers = root / "answers" / account
        self.settings_path = root / "settings" / f"{account}.json"

    def load(self) -> tuple[list[Proposal], list[Proposal]]:
        """Pending and recent proposals (empty when the file is missing or unreadable)."""
        try:
            d = json.loads(self.path.read_text(encoding="utf-8"))
            return (
                [Proposal(**p) for p in d.get("pending", [])],
                [Proposal(**p) for p in d.get("recent", [])],
            )
        except (OSError, ValueError, TypeError):
            return [], []

    def save(
        self, pending: list[Proposal], recent: list[Proposal], settings: ApprovalSettings
    ) -> None:
        """Write the account's file atomically (the page reads it at any moment)."""
        self.root.mkdir(parents=True, exist_ok=True)
        data = {
            "account": self.account,
            "settings": {
                "wait_minutes": self.wait(settings),
                "auto_take_min_confidence": self.threshold(settings),
                "max_drift_r": str(settings.max_drift_r),
            },
            "pending": [asdict(p) for p in pending],
            "recent": [asdict(p) for p in recent[-RECENT:]],
        }
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=1), encoding="utf-8")
        os.replace(tmp, self.path)

    def _override(self, key: str, low: int, high: int) -> int | None:
        """The user's setting ``key`` from the page or Telegram, if present and in range."""
        try:
            raw = json.loads(self.settings_path.read_text(encoding="utf-8"))
            value = raw[key]
        except (OSError, ValueError, KeyError, TypeError):
            return None
        # Reason: 0.9 or true must not read as 0 (no wait) or 1; only a whole number counts.
        if type(value) is not int:
            return None
        # Reason: a hand-edited or damaged file must not turn auto-take on for everything.
        return value if low <= value <= high else None

    def user_setting(self, key: str) -> int | None:
        """The user's own setting (``wait_minutes``/``auto_take_min_confidence``), if any."""
        high = MAX_WAIT if key == "wait_minutes" else 101
        return self._override(key, 0, high)

    def threshold(self, settings: ApprovalSettings) -> int:
        """The confidence threshold now: the user's setting, else the config."""
        v = self._override("auto_take_min_confidence", 0, 101)
        return settings.auto_take_min_confidence if v is None else v

    def wait(self, settings: ApprovalSettings) -> int:
        """Minutes a proposal waits for a tap now (0: none): the user's setting, else config."""
        v = self._override("wait_minutes", 0, MAX_WAIT)
        return settings.wait_minutes if v is None else v

    def answer(self, p: Proposal) -> str | None:
        """The user's tap for ``p`` (``take``/``skip``), or None. A wrong token counts as none."""
        try:
            raw = json.loads((self.answers / f"{p.id}.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if not isinstance(raw, dict) or not hmac.compare_digest(str(raw.get("token", "")), p.token):
            return None
        action = raw.get("action")
        return action if action in ACTIONS else None

    def forget_answer(self, p: Proposal) -> None:
        """Remove a used answer file (the bot owns cleanup; failures are harmless)."""
        try:
            (self.answers / f"{p.id}.json").unlink()
        except OSError:
            pass


def write_answer(root: Path, account: str, proposal_id: str, token: str, action: str) -> bool:
    """
    Record a tap for the bot to pick up (used by the approval page).

    Args:
        root (Path): ``data/approvals``.
        account (str): Account name.
        proposal_id (str): The proposal's id.
        token (str): The proposal's token.
        action (str): ``take`` or ``skip``.

    Returns:
        bool: True if the proposal is pending with that token and the tap was written.
    """
    if action not in ACTIONS or not proposal_id.replace("-", "").isalnum():
        return False
    store = ApprovalStore(root, account)
    pending, _ = store.load()
    match = next((p for p in pending if p.id == proposal_id), None)
    if match is None or not hmac.compare_digest(match.token, token):
        return False
    store.answers.mkdir(parents=True, exist_ok=True)
    out = store.answers / f"{proposal_id}.json"
    tmp = out.with_suffix(".tmp")
    tmp.write_text(json.dumps({"action": action, "token": token}), encoding="utf-8")
    os.replace(tmp, out)
    return True


def write_threshold(root: Path, account: str, value: int) -> bool:
    """
    Set the auto-take confidence threshold from the approval page.

    Args:
        root (Path): ``data/approvals``.
        account (str): Account name; it must already have a bot file (approval on).
        value (int): 0-100, or 101 for never.

    Returns:
        bool: True if written.
    """
    return 0 <= value <= 101 and _write_setting(root, account, "auto_take_min_confidence", value)


def write_wait(root: Path, account: str, minutes: int) -> bool:
    """
    Set how long proposals wait for a tap (Telegram ``/wait``); 0 means no wait.

    Args:
        root (Path): ``data/approvals``.
        account (str): Account name; it must already have a bot file (approval on).
        minutes (int): 0 to ``MAX_WAIT``; the bot also keeps it under one bar.

    Returns:
        bool: True if written.
    """
    return 0 <= minutes <= MAX_WAIT and _write_setting(root, account, "wait_minutes", minutes)


def _write_setting(root: Path, account: str, key: str, value: int) -> bool:
    """Store one approval setting; False when approval is off for the account."""
    if not (root / f"{account}.json").exists():
        return False
    merge_setting(root, account, key, value)
    return True


def merge_setting(root: Path, account: str, key: str, value: Any) -> None:
    """Merge one user setting into ``settings/<account>.json`` (the other keys are kept)."""
    path = ApprovalStore(root, account).settings_path
    with _SETTINGS_LOCK:
        try:
            current = json.loads(path.read_text(encoding="utf-8"))
            current = current if isinstance(current, dict) else {}
        except (OSError, ValueError):
            current = {}
        current[key] = value
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(current), encoding="utf-8")
        os.replace(tmp, path)


def drift_r(p: Proposal, price: Decimal) -> Decimal | None:
    """How far ``price`` is from the proposed entry, in stop distances (None without a stop)."""
    if p.stop_price is None:
        return None
    entry, stop = Decimal(p.price), Decimal(p.stop_price)
    if entry == stop:
        return None
    return abs(price - entry) / abs(entry - stop)


def due_outcome(
    p: Proposal,
    tap: str | None,
    now: datetime,
    price: Decimal | None,
    settings: ApprovalSettings,
    threshold: int,
) -> str | None:
    """
    What happens to a pending proposal now, or None to keep waiting.

    Order: a run-off price drops it even after a ``take`` (the setup is gone); then the tap;
    then the end of the wait, where the confidence threshold decides.

    Args:
        p (Proposal): Pending proposal.
        tap (str | None): The user's tap, if any.
        now (datetime): Wall time (UTC).
        price (Decimal | None): Latest price (None: unknown; never fills blind).
        settings (ApprovalSettings): The account's settings.
        threshold (int): Current auto-take threshold.

    Returns:
        str | None: One of ``OUTCOMES`` (before the open is tried), or None.
    """
    if tap == "skip":
        return "skipped"
    if price is None:
        # Reason: without a price nothing can fill; a take waits, the end of the wait drops.
        return "stale" if now >= datetime.fromisoformat(p.expires_at) else None
    far = drift_r(p, price)
    if far is not None and far > settings.max_drift_r:
        return "drifted"
    if tap == "take":
        return "taken"
    if now >= datetime.fromisoformat(p.expires_at):
        conf = p.confidence
        return "auto_taken" if conf is not None and conf >= threshold else "auto_skipped"
    return None


def expires(now: datetime, wait_minutes: int, bar_close: datetime, step: timedelta) -> datetime:
    """When the wait ends: ``wait_minutes`` from now, never past the next bar's close."""
    return min(now + timedelta(minutes=wait_minutes), bar_close + step)


def rundown(p: Proposal, threshold: int) -> str:
    """
    The notification text: what the trade is, why, and what a timeout does. ASCII only.

    Args:
        p (Proposal): The proposal.
        threshold (int): Current auto-take threshold.

    Returns:
        str: A few short lines.
    """
    conf = "?" if p.confidence is None else str(p.confidence)
    head = f"{p.side.upper()} {p.market} @ {p.price}"
    lines = [head]
    if p.stop_price:
        tps = " / ".join(p.take_profits) if p.take_profits else "-"
        lines.append(f"Stop {p.stop_price} | TPs {tps}")
    if p.collateral_usd and p.leverage:
        risk = f", risk ~${p.risk_usd}" if p.risk_usd else ""
        lines.append(f"${p.collateral_usd} at {p.leverage}x{risk}")
    names = {"rule": "trend rule", "flip": "reversal flip", "ai_open": "AI open"}
    who = names.get(p.source, p.source)
    lines.append(f"From: {who}. Confidence {conf}/100 ({p.confidence_source or 'none'})")
    if p.reason:
        lines.append(f"Why: {p.reason[:220]}")
    if p.challenge:
        lines.append(f"Against: {p.challenge[:160]}")
    go = "goes ahead" if p.confidence is not None and p.confidence >= threshold else "is skipped"
    lines.append(f"No answer by {p.expires_at[11:16]} UTC: {go} (threshold {threshold}).")
    return "\n".join(lines).encode("ascii", "replace").decode()


def as_dict(p: Proposal) -> dict[str, Any]:
    """A proposal as a plain dict (for events)."""
    return {k: v for k, v in asdict(p).items() if k != "token"}
