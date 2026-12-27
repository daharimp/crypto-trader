"""EXP-2026-042: how often was a winner no longer watched because the AI had moved its stop?

Accounts without a take-profit ladder (the spot-perps pair) keep no first stop. Until ADR-096
a stop moved by the AI therefore erased the position's R, so the position could not trigger an
AI question and the AI could not bank profit on it. This reads an account's own journal, rebuilds
each open position and, on every 4h bar after the AI moved its stop, asks today's ``r_now`` for
its R at the journaled price. Counted: bars at 1R or more, and whether the AI was asked about the
coin on that bar. Borrow fees are left out, which
makes one R up to about 2% wider than live, so the count can only be slightly low.

It also checks R itself: the ``r_unit`` journaled while the stop was still in place against the
one the code gives with the moved stop.

Run: ``uv run python research/run_exp042.py <logs dir> <config dir>``. Past paper data only; it
says nothing about whether the AI's extra answers would have made money.
"""

from __future__ import annotations

import json
import sys
from collections import Counter, defaultdict
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

from trader.perps import ai_decisions as ai
from trader.perps.math import PerpSide
from trader.perps.params import load_perps_params
from trader.perps.position import PerpPosition
from trader.perps.simulator import PaperPerpsAccount

ACCOUNTS = {"spot-perps": "jupiter-spot-perps.yaml", "spot-perps-500": "spot-perps-500.yaml"}


def _rows(path: Path) -> list[dict[str, Any]]:
    return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip()]


def run(logs: Path, configs: Path, account: str) -> None:
    """Print one account's bars at 1R or more after the AI moved a stop."""
    params = load_perps_params(configs, ACCOUNTS[account])
    bars: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for e in _rows(logs / f"perps-{account}-events.jsonl"):
        bars[e["at_utc"]].append(e)
    acct = PaperPerpsAccount.start(params, datetime.fromisoformat(min(bars)))
    unit: dict[str, Decimal] = {}
    total: Counter[str] = Counter()
    print(f"== {account}")
    for at, events in sorted(bars.items()):
        # Reason: a stop moved on this bar was moved by the question being counted.
        moved = {m for m, p in acct.positions.items() if p.moved_stop is not None}
        asked = {e["market"]: e for e in events if e["event"] == "AI_DECISION" and e.get("price")}
        prices = {e["market"]: e["price"] for e in events if e["event"] == "TA_READ"}
        prices.update({m: e["price"] for m, e in asked.items()})
        for m in sorted(moved & set(prices)):
            r = ai.r_now(acct, m, Decimal(prices[m]))
            assert r is not None
            if r < 1:
                continue
            total["bars at 1R+"] += 1
            total["asked" if m in asked else "NOT ASKED"] += 1
            print(at[:16], m, f"R {r:.2f}", "asked" if m in asked else "NOT ASKED")
        for e in events:
            m = e.get("market", "")
            if e["event"] == "OPENED":
                acct.positions[m] = PerpPosition(
                    m,
                    PerpSide(e["side"]),
                    Decimal(e["size_usd"]),
                    Decimal(e["collateral_usd"]),
                    Decimal(e["entry"]),
                    datetime.fromisoformat(at),
                )
                unit.pop(m, None)
            elif e["event"] == "CLOSED":
                acct.positions.pop(m, None)
            elif e["event"] == "AI_DECISION" and (p := acct.positions.get(m)) is not None:
                if e.get("r_unit"):
                    unit[m] = Decimal(e["r_unit"])
                if e["action"] == "tighten_stop" and e["applied"]:
                    p.moved_stop = Decimal(e["stop_price"])
                    now = ai.r_unit(acct, m)
                    assert now is not None
                    print(
                        at[:16], m, f"stop to {e['stop_price']}; R was {unit[m]:.3f}, is {now:.3f}"
                    )
    print("total", dict(total))


if __name__ == "__main__":
    for name in ACCOUNTS:
        run(Path(sys.argv[1]), Path(sys.argv[2]), name)
