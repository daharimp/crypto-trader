"""Close every open position of a stopped paper account at its last saved marks (ADR-063).

Used when the owner ends an account's trades by hand, for example before retiring it. Each
close is journaled as an ordinary ``CLOSED`` event with the owner's reason, so the run's
summary and the reviews count it like any other trade. Paper only: nothing leaves the state
file and the event log.
"""

from __future__ import annotations

import json
import os
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

from .account_state import dump_account, load_account
from .params import PerpsParams


class CloseAllError(RuntimeError):
    """The saved run cannot be closed (missing, unreadable, or without a mark)."""


def close_all(
    params: PerpsParams, state_path: Path, events_path: Path, reason: str, now: datetime
) -> list[dict[str, Any]]:
    """
    Close each open position at the last bar's close saved in the run (``meta.marks``).

    Stop the account's service first: a running session would write its own copy back.

    Args:
        params (PerpsParams): The account's settings (fees come from them).
        state_path (Path): The account's state file.
        events_path (Path): The account's event log; the ``CLOSED`` lines are appended.
        reason (str): Why the trades end; journaled on every close.
        now (datetime): Time of the close (UTC).

    Returns:
        list[dict[str, Any]]: The events written (empty when nothing was open).

    Raises:
        CloseAllError: No saved run, an unreadable one, or an open coin without a mark.
    """
    if not reason.strip():
        raise CloseAllError("a reason is required")
    if not state_path.exists():
        raise CloseAllError(f"no saved run at {state_path}")
    try:
        d = json.loads(state_path.read_text(encoding="utf-8"))
        acct = load_account(params, d["account"])
        marks = {m: Decimal(v) for m, v in d["meta"].get("marks", {}).items()}
    except (ValueError, KeyError, TypeError) as exc:
        raise CloseAllError(f"unreadable perps session state: {exc}") from exc
    unmarked = sorted(set(acct.positions) - set(marks))
    if unmarked:
        # Reason: never invent a price; a coin without a saved close stays open (fail closed).
        raise CloseAllError(f"no saved price for {', '.join(unmarked)}; nothing was closed")
    for market in sorted(acct.positions):
        acct.close(market, marks, now, f"OWNER_CLOSED: {reason.strip()}")
    events, acct.events = acct.events, []
    if not events:
        return []
    d["account"] = dump_account(acct)
    tmp = state_path.with_suffix(".tmp")
    tmp.write_text(json.dumps(d, indent=1, sort_keys=True), encoding="utf-8")
    os.replace(tmp, state_path)  # Reason: atomic, as in PerpsSession._save.
    with events_path.open("a", encoding="utf-8") as f:
        for e in events:
            f.write(json.dumps(e, sort_keys=True) + "\n")
    return events
