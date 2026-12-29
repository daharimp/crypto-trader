"""The owner's AI mode switch, one per paper perps account (ADR-106). Paper only.

Owner, 2026-12-29 01:38 UTC: "should always have the option to go full ai authority or not".
Telegram ``/ai main full`` stores a choice; the bot takes it up at its next cycle, without a
reset or a redeploy:

* ``rules``: the AI is asked and graded but changes nothing (``ai_decisions: shadow``).
* ``exits``: it may close, take profit and tighten a stop at any R, and skip a due entry; it may
  not open or re-enter.
* ``full``: ``ai_authority: full`` (ADR-087), including an open on a confirmed setup.
* ``limited``: the ADR-059/076 limits (``act`` without authority): what most accounts run
  without a choice, and where a pull-back from ``full`` lands.

``configs/ai_modes.yaml`` can carry an owner's choice made outside Telegram; it counts as one
command given at its ``approved_at``. Without any choice nothing here changes the account.
The pull-back (``ai_authority.guard``) still applies to a choice, and only a command
sent *after* it lifts it. Every mode keeps the code's sizing and stops; the rules-only copies never
read a choice.

Files under ``data/approvals`` (the only folder the Telegram service can see):

* ``settings/<account>.json``: the user's settings (ADR-088); key ``ai`` is ``{"mode", "id",
  "at"}``, written by the Telegram service.
* ``ai/<account>.json``: the bot's true mode now, written by the bot for ``/ai``.
"""

from __future__ import annotations

import dataclasses
import json
import logging
import os
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import yaml

from .ai_authority import SHADOWS, gap_points, turn_on_command
from .approvals import merge_setting
from .params import PerpsParams
from .simulator import PaperPerpsAccount

log = logging.getLogger(__name__)

MODES = {
    "rules": "asked and graded, changes nothing",
    "limited": "acts on positions from its R threshold up, may skip or re-enter; never opens",
    "exits": "may close, bank and tighten stops at any R and skip an entry; never opens",
    "full": "also opens on a confirmed setup and re-enters",
}
ACCOUNTS = tuple(SHADOWS)
# mode -> (ai_decisions, ai_authority)
_PARAMS = {
    "rules": ("shadow", None),
    "limited": ("act", None),
    "exits": ("act", "exits"),
    "full": ("act", "full"),
}
USAGE = (
    f"Usage: /ai (list), /ai <bot|all> <{'|'.join(MODES)}>, e.g. /ai main full\n"
    f"Bots: {', '.join(ACCOUNTS)}\n" + "\n".join(f"{m}: {what}" for m, what in MODES.items())
)


def read_choice(root: Path, account: str) -> dict[str, str] | None:
    """The owner's stored choice ``{"mode", "id", "at"}``; None if absent or not valid."""
    try:
        raw = json.loads((root / "settings" / f"{account}.json").read_text(encoding="utf-8"))
        c = {k: raw["ai"][k] for k in ("mode", "id", "at")}
    except (OSError, ValueError, KeyError, TypeError):
        return None
    if not all(isinstance(v, str) and v for v in c.values()) or c["mode"] not in MODES:
        return None
    return c if _when(c["at"]) is not None else None


def read_shipped(config: Path | None, account: str) -> dict[str, str] | None:
    """
    The owner's choice in ``configs/ai_modes.yaml`` as one command, or None.

    Args:
        config (Path | None): The file; missing, malformed or dated in the future: no choice.
        account (str): Account name.

    Returns:
        dict[str, str] | None: ``{"mode", "id", "at", "ref"}``; the id is the same on every read.
    """
    if config is None:
        return None
    try:
        e = yaml.safe_load(config.read_text(encoding="utf-8"))["accounts"][account]
        mode, ref, by, at = e["mode"], e["ref"], e["approved_by"], e["approved_at"]
    except (OSError, ValueError, KeyError, TypeError, yaml.YAMLError):
        return None
    if not all(isinstance(v, str) and v for v in (mode, ref, by, at)):
        return None
    when = _when(at)
    # Reason: a mistyped future date would beat every later /ai command until that day.
    if by != "owner" or mode not in MODES or when is None or when > datetime.now(UTC):
        return None
    return {"mode": mode, "id": f"{ref}@{at}", "at": at, "ref": ref}


def _when(at: object) -> datetime | None:
    """An ISO time with a zone, or None."""
    try:
        t = datetime.fromisoformat(str(at))
    except ValueError:
        return None
    return t if t.tzinfo is not None else None


def _outdated(asked: dict[str, str], pulled_back_at: object, to: str) -> bool:
    """
    Whether a command is older than the pull-back and would give the AI back what it took.

    The owner sent it before knowing about the pull-back, so it may only restrict: ``rules``
    always, and any mode below ``full`` when the AI was pulled back from ``full`` (to ``act``).
    """
    sent, back = _when(asked["at"]), _when(pulled_back_at)
    if sent is None or back is None or sent > back:
        return False
    return asked["mode"] != "rules" and (to != "act" or asked["mode"] == "full")


def _stale(meta: dict[str, Any], asked: dict[str, str]) -> bool:
    """``_outdated`` against the run's own pull-back, if it has one."""
    rec = meta.get("ai_authority") or {}
    when = rec.get("known_at") or rec.get("revoked_at")
    return bool(rec.get("revoked")) and _outdated(asked, when, str(rec.get("to", "act")))


def pending(
    meta: dict[str, Any], account: str, root: Path | None, config: Path | None
) -> dict[str, str] | None:
    """The owner's command the bot will take up at its next cycle, or None."""
    asked = _unseen(meta, account, root, config)
    return None if asked is None or _stale(meta, asked) else asked


def _unseen(
    meta: dict[str, Any], account: str, root: Path | None, config: Path | None
) -> dict[str, str] | None:
    """
    The owner's newest command the bot has not seen yet, or None.

    The shipped choice counts only if it is newer than the stored Telegram command and than the
    last command taken up, so it applies once and never undoes a later command or a pull-back.

    Args:
        meta (dict[str, Any]): The session's saved facts.
        account (str): Account name.
        root (Path | None): ``data/approvals``.
        config (Path | None): ``configs/ai_modes.yaml``.

    Returns:
        dict[str, str] | None: ``{"mode", "id", "at"}``, with ``ref`` for a shipped choice.
    """
    done = meta.get("ai_mode") or {}
    stored = read_choice(root, account) if root is not None else None
    shipped = read_shipped(config, account)
    if shipped is not None:
        at = _when(shipped["at"])
        others = [_when(x["at"]) for x in (stored, done) if x and x.get("at")]
        if at is not None and all(t is None or at > t for t in others):
            return shipped
    if stored is None or stored["id"] == done.get("id"):
        return None
    if "ref" in done:  # Reason: a shipped choice was newer than this one when it was taken up.
        sent, last = _when(stored["at"]), _when(done.get("at"))
        if sent is not None and last is not None and sent <= last:
            return None
    return stored


def write_choice(root: Path, account: str, mode: str, now: datetime) -> bool:
    """
    Store the owner's choice for one account (Telegram ``/ai``).

    Args:
        root (Path): ``data/approvals``.
        account (str): One of ``ACCOUNTS``.
        mode (str): One of ``MODES``.
        now (datetime): When it was asked.

    Returns:
        bool: True if written; False for an unknown account or mode.
    """
    if account not in ACCOUNTS or mode not in MODES:
        return False
    # Reason: the id tells a repeated command from an old choice, so a pull-back is lifted
    # only by a command the owner sent after it.
    merge_setting(root, account, "ai", {"mode": mode, "id": os.urandom(6).hex(),
                                        "at": now.isoformat()})  # fmt: skip
    return True


def _default(decisions: str | None, authority: str | None) -> str:
    """The mode an account's own config gives it."""
    if decisions is None:
        return "off"
    if decisions == "shadow":
        return "rules"
    return "full" if authority == "full" else "limited"


def _before(meta: dict[str, Any], default: str) -> str:
    """The owner's choice the bot has taken up, else the config's mode (pull-back ignored)."""
    return str((meta.get("ai_mode") or {}).get("mode") or default)


def _now(meta: dict[str, Any], default: str) -> str:
    before = _before(meta, default)
    rec = meta.get("ai_authority") or {}
    if before not in ("rules", "off") and rec.get("revoked"):
        return "rules" if rec.get("to", "act") == "shadow" else "limited"
    return before


def saved_mode(meta: dict[str, Any]) -> str:
    """The true mode of a saved run, from its state alone (for status pages)."""
    st = meta.get("settings") or {}
    return _now(meta, _default(st.get("ai_decisions"), st.get("ai_authority")))


def sync(
    acct: PaperPerpsAccount,
    meta: dict[str, Any],
    account: str,
    root: Path | None,
    at: datetime,
    take_new: bool = True,
    config: Path | None = None,
) -> None:
    """
    Take up a new command and run the account in the mode the owner chose.

    Call at the start of a cycle, before ``ai_authority.guard`` (which re-applies a pull-back).
    A command that changes the mode, or lifts a pull-back, is journaled as ``AI_MODE_CHANGED``
    and starts the comparison with the rules-only copy afresh. One sent before the pull-back that
    would lift it is only noted (``AI_MODE_COMMAND_OUTDATED``), once, and never acted on.

    Args:
        acct (PaperPerpsAccount): The account; only its AI settings change.
        meta (dict[str, Any]): The session's saved facts; ``ai_mode`` keeps the choice.
        account (str): Account name.
        root (Path | None): ``data/approvals``; None reads no command.
        at (datetime): Event time.
        take_new (bool): False when this cycle has no new bar and so saves nothing.
        config (Path | None): ``configs/ai_modes.yaml``; None reads no shipped choice.
    """
    # Reason: a rules-only copy has no AI step and is the yardstick; it never reads a choice.
    if account not in ACCOUNTS or acct.params.ai_decisions is None:
        return
    asked = _unseen(meta, account, root, config) if take_new else None
    if asked is not None and _stale(meta, asked):
        kept = {k: v for k, v in (meta.get("ai_mode") or {}).items() if k != "ref"}
        meta["ai_mode"] = {**kept, **{k: v for k, v in asked.items() if k != "mode"}}
        acct._log(at, "AI_MODE_COMMAND_OUTDATED", asked=asked["mode"], asked_at=asked["at"],
                  ref=asked.get("ref", "telegram"),
                  pulled_back_at=meta["ai_authority"].get("known_at")
                  or meta["ai_authority"].get("revoked_at"))  # fmt: skip
    elif asked is not None:
        revoked = bool((meta.get("ai_authority") or {}).get("revoked"))
        old = _now(meta, _default(acct.params.ai_decisions, acct.params.ai_authority))
        meta["ai_mode"] = {**asked, "since": at.isoformat(), "by": "owner"}
        # Reason: asking for the mode it already runs must not reset the 5-point comparison.
        if old != asked["mode"] or revoked:
            meta["ai_authority"] = {}
            acct._log(at, "AI_MODE_CHANGED", old=old, new=asked["mode"], who="owner",
                      ref=asked.get("ref", "telegram"), asked_at=asked["at"],
                      was_pulled_back=revoked)  # fmt: skip
    mode = (meta.get("ai_mode") or {}).get("mode")
    if mode in _PARAMS:
        decisions, authority = _PARAMS[mode]
        acct.params = dataclasses.replace(
            acct.params, ai_decisions=decisions, ai_authority=authority
        )


def status(
    params: PerpsParams,
    meta: dict[str, Any],
    account: str,
    state_dir: Path,
    asks: bool,
    waiting: str | None = None,
) -> dict[str, Any]:
    """
    An account's true AI mode now, as plain values for ``/ai`` and the startup alert.

    Args:
        params (PerpsParams): The account's own config.
        meta (dict[str, Any]): The session's saved facts.
        account (str): Account name.
        state_dir (Path): ``data/state`` (the rules-only copy's file is read there).
        asks (bool): Whether the bot has a model and key to ask.
        waiting (str | None): Mode of a command not taken up yet (``pending``).

    Returns:
        dict[str, Any]: Mode, the mode before a pull-back, its time, the gap in points (None
        when unknown), the id of the last command taken up.
    """
    default = _default(params.ai_decisions, params.ai_authority)
    rec = meta.get("ai_authority") or {}
    now, before = _now(meta, default), _before(meta, default)
    gap = gap_points(meta, account, state_dir)
    return {
        "account": account,
        "mode": now,
        "before": before,
        "chosen": (meta.get("ai_mode") or {}).get("mode"),
        "id": (meta.get("ai_mode") or {}).get("id"),
        "pulled_back_at": (rec.get("known_at") or rec.get("revoked_at")) if now != before else None,
        "gap_pts": None if gap is None else f"{gap:.1f}",
        "since": rec.get("since"),
        "asks": asks,
        "waiting": waiting,
        "last_cycle_utc": meta.get("last_cycle_utc"),
    }


def publish(root: Path, st: dict[str, Any]) -> None:
    """
    Write ``status`` for the Telegram service when it changed. Never raises for a file error.

    Args:
        root (Path): ``data/approvals``.
        st (dict[str, Any]): Output of ``status``.
    """
    path = root / "ai" / f"{st['account']}.json"
    old = _load(path)
    if st["gap_pts"] is None and old.get("since") == st["since"]:
        # Reason: right after a candle the copy may be a bar behind; keep the last real gap.
        st = {**st, "gap_pts": old.get("gap_pts")}
    if st == old:
        return
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(st), encoding="utf-8")
        os.replace(tmp, path)
    except OSError as exc:
        log.warning(f"AI mode status not written: {exc}")


def _load(path: Path) -> dict[str, Any]:
    try:
        d = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return d if isinstance(d, dict) else {}


def _day(iso: object) -> str:
    try:
        return f"{datetime.fromisoformat(str(iso)):%b %d %H:%M} UTC"
    except ValueError:
        return "?"


def line(st: dict[str, Any], waiting: str | None = None) -> str:
    """
    One plain line for an account's ``status``.

    Args:
        st (dict[str, Any]): Output of ``status``.
        waiting (str | None): A mode asked for since the bot's report; None: the report's own.

    Returns:
        str: The true mode, any pull-back with the command that lifts it, and the gap.
    """
    mode, before = st.get("mode"), str(st.get("before"))
    parts = [f"AI mode {mode}" + ("" if st.get("chosen") or mode != before else " (default)")]
    if mode != before:
        parts.append(
            f"pulled back from {before} on {_day(st.get('pulled_back_at'))}, "
            f"turn back on with {turn_on_command(str(st.get('account')), before)}"
        )
    if st.get("gap_pts") is not None:
        gap = float(st["gap_pts"])
        way = "ahead of" if gap >= 0 else "behind"
        parts.append(f"{abs(gap):.1f} points {way} its rules copy since {_day(st.get('since'))}")
    if not st.get("asks"):
        parts.append("the AI is not running (no key or model)")
    if waiting := waiting or st.get("waiting"):
        parts.append(f"{waiting} asked, starts at its next candle check")
    return "; ".join(parts)


def overview(root: Path) -> str:
    """The ``/ai`` list: every account's true mode, as its bot last reported it."""
    out = []
    for a in ACCOUNTS:
        st, asked = _load(root / "ai" / f"{a}.json"), read_choice(root, a)
        waiting = asked["mode"] if asked and asked["id"] != st.get("id") else None
        to = "act" if st.get("before") == "full" else "shadow"
        if asked and _outdated(asked, st.get("pulled_back_at"), to):
            waiting = None  # Reason: sent before the pull-back, so the bot will not act on it.
        if not st:
            out.append(
                f"{a}: no report from the bot yet" + (f"; {waiting} asked" if waiting else "")
            )
            continue
        out.append(f"{a}: {line(st, waiting)}")
    return "\n".join([*out, USAGE])


def command(root: Path, text: str, now: datetime) -> str:
    """
    Answer one ``/ai`` message from the owner's chat (the caller checked the chat).

    Args:
        root (Path): ``data/approvals``.
        text (str): The message, e.g. ``/ai main full``.
        now (datetime): When the owner sent it.

    Returns:
        str: The reply; anything not understood changes nothing and gets the usage text.
    """
    words = text.lower().split()[1:]
    if not words:
        return overview(root)
    if len(words) != 2 or words[1] not in MODES or words[0] not in (*ACCOUNTS, "all"):
        return f"Not understood, nothing changed.\n{USAGE}"
    name, mode = words
    done = []
    try:
        for a in ACCOUNTS if name == "all" else (name,):
            write_choice(root, a, mode, now)
            done.append(a)
    except OSError as exc:
        log.error(f"AI mode not saved: {exc}")
        return f"Could not save it. Saved for: {', '.join(done) or 'none'}"
    return (
        f"AI mode {mode} ({MODES[mode]}) saved for {', '.join(done)}. Each bot takes it up at "
        "its next candle check (every 1h or 4h) and tells you when the mode changes."
    )
