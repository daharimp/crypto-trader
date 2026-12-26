"""EXP-2026-041: how many AI questions were about trades the account is too small to open?

Reads a $500 twin's own journal and counts, per UTC day, the bars on which the AI was asked,
the entries it was asked about, and how many of those failed ``contract_fits`` (ADR-095) at that
bar's equity and price. A bar whose only reason to ask was such an entry would not have been
asked at all: no flip or other entry was due and no position was at 1R or more.

Every refused trade in the journal is also checked, in both directions: each
``PERP_BELOW_ONE_CONTRACT`` refusal that ``contract_fits`` misses (it still gets asked, as
today) and each trade that opened although ``contract_fits`` says it cannot (must be 0).

Run: ``uv run python research/run_exp041.py <logs dir> <config dir>``. Past paper data only.
"""

from __future__ import annotations

import json
import sys
from collections import Counter, defaultdict
from decimal import Decimal
from pathlib import Path
from typing import Any

from trader.perps.params import load_perps_params
from trader.perps.risk import contract_fits


def _rows(path: Path) -> list[dict[str, Any]]:
    return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip()]


def run(logs: Path, configs: Path, account: str) -> None:
    """Print one account's daily counts and the check against its journaled opens."""
    params = load_perps_params(configs, f"{account}.yaml")
    curve = [
        (r["at_utc"], Decimal(r["equity_usd"]))
        for r in _rows(logs / f"perps-{account}-equity.jsonl")
    ]
    bars: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for e in _rows(logs / f"perps-{account}-events.jsonl"):
        bars[e["at_utc"]].append(e)
    held: dict[str, dict[str, Any]] = {}
    days: dict[str, Counter[str]] = defaultdict(Counter)
    check: Counter[str] = Counter()
    for at, events in sorted(bars.items()):
        past = [q for t, q in curve if t <= at]
        equity = past[-1] if past else params.starting_collateral_usd
        # Reason: the curve is read after the bar's opens; the decision comes before their fees.
        equity += sum(Decimal(e["fee_usd"]) for e in events if e["event"] == "OPENED")
        asked = [e for e in events if e["event"] == "AI_DECISION" and e.get("price")]
        entries = {e["market"]: Decimal(e["price"]) for e in asked if e["market"] not in held}
        small = {m for m, px in entries.items() if not contract_fits(params, equity, m, px)}
        other = bool(set(entries) - small)
        for e in asked:
            if (pos := held.get(e["market"])) is None:
                continue
            if e.get("refused") == "the rule closes this position on this bar":
                other = True
            if e.get("r_unit"):
                sign = 1 if pos["side"] == "long" else -1
                move = (Decimal(e["price"]) - Decimal(pos["entry"])) * sign
                other = other or move >= Decimal(e["r_unit"])
        day = days[at[:10]]
        day["asked"] += bool(asked)
        day["entries"] += len(entries)
        day["too small"] += len(small)
        day["bars saved"] += bool(small) and not other
        for e in events:
            if e["event"] == "OPENED":
                fits = contract_fits(params, equity, e["market"], Decimal(e["entry"]))
                check["opened, fits" if fits else "OPENED, SAID IMPOSSIBLE"] += 1
                held[e["market"]] = e
            elif e["event"] == "CLOSED":
                held.pop(e["market"], None)
            elif e["event"] == "OPEN_REJECTED" and "PERP_BELOW_ONE_CONTRACT" in e["reasons"]:
                seen = e["market"] in small
                check["refused, caught" if seen else "refused, still asked"] += 1
    print(f"== {account}")
    total: Counter[str] = Counter()
    for d, c in sorted(days.items()):
        if c["asked"]:
            print(d, *(f"{k} {c[k]:>3}" for k in ("asked", "entries", "too small", "bars saved")))
        total.update(c)
    print("total", dict(total))
    print("check", dict(check))


if __name__ == "__main__":
    for name in ("main-500", "degen-500"):
        run(Path(sys.argv[1]), Path(sys.argv[2]), name)
