"""EXP-2026-043: how often did the AI lean on a take-profit ladder the account does not have?

The shared AI prompt says every trade has a take-profit ladder. The spot-perps pair has none.
This reads those accounts' own journals and counts the AI's calls on open positions, how many
reasons name a ladder as managing the trade, and how many of those positions stood at 1R or
more, where the AI may bank profit itself. A reason that says there is no next TP is counted
apart: the model had worked it out.

R is read as live: the journaled ``r_unit``; without one (before it was journaled, or ADR-096)
the configured stop's distance at the entry price.

Run: ``uv run python research/run_exp043.py <logs dir> <config dir>``. Past paper data only. It
counts wrong beliefs; it does not show that a correct one would have made more money.
"""

from __future__ import annotations

import json
import re
import sys
from collections import Counter
from datetime import datetime
from decimal import Decimal
from pathlib import Path

from trader.perps import ai_decisions as ai
from trader.perps.math import PerpSide
from trader.perps.params import load_perps_params
from trader.perps.position import PerpPosition
from trader.perps.simulator import PaperPerpsAccount

ACCOUNTS = {"spot-perps": "jupiter-spot-perps.yaml", "spot-perps-500": "spot-perps-500.yaml"}
KNOWS = re.compile(r"no (next tp|ladder|take-profit ladder)", re.I)


def run(logs: Path, configs: Path, account: str) -> None:
    """Print one account's counts and every ladder reason given at 1R or more."""
    params = load_perps_params(configs, ACCOUNTS[account])
    text = (logs / f"perps-{account}-events.jsonl").read_text(encoding="utf-8")
    rows = [json.loads(x) for x in text.splitlines() if x.strip()]
    acct = PaperPerpsAccount.start(params, datetime.fromisoformat(rows[0]["at_utc"]))
    n: Counter[str] = Counter()
    print(f"== {account}: ladder in config: {bool(params.take_profits)}")
    # Reason: a bar's CLOSED line comes before the call that caused it, and OPENED after the
    # calls, so a call on a position closed on its own bar is skipped (counted below).
    for e in rows:
        m = e.get("market", "")
        if e["event"] == "OPENED":
            acct.positions[m] = PerpPosition(
                m,
                PerpSide(e["side"]),
                Decimal(e["size_usd"]),
                Decimal(e["collateral_usd"]),
                Decimal(e["entry"]),
                datetime.fromisoformat(e["at_utc"]),
            )
        elif e["event"] == "CLOSED":
            acct.positions.pop(m, None)
        elif e["event"] == "AI_DECISION" and e.get("price"):
            says = "ladder" in e["reason"].lower()
            p = acct.positions.get(m)
            if p is None or p.side.value != e["side"]:
                n["not on an open position"] += 1
                n["not on an open position, names a ladder"] += says
                continue
            px = Decimal(e["price"])
            sign = 1 if p.side == PerpSide.LONG else -1
            unit = Decimal(e["r_unit"]) if e.get("r_unit") else ai.r_unit(acct, m)
            assert unit is not None
            r = (px - p.entry_price) * sign / unit
            where = "1R or more" if r >= 1 else "below 1R"
            n[f"{where}: calls"] += 1
            if not says:
                continue
            kind = "knows there is none" if KNOWS.search(e["reason"]) else "names a ladder"
            n[f"{where}: {kind}"] += 1
            if r >= 1:
                print(e["at_utc"][:16], m, f"R {r:.2f}", e["action"], f"[{kind}]", e["reason"])
    for k in sorted(n):
        print(f"  {k}: {n[k]}")


if __name__ == "__main__":
    for name in ACCOUNTS:
        run(Path(sys.argv[1]), Path(sys.argv[2]), name)
