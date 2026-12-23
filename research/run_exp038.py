"""EXP-2026-038: what the AI's lost entry answers and misplaced re-entries cost (ADR-090).

Reads every perps event line in the git history of the crypto-trader-ops clone, then
1. feeds each flip bar's journaled answers to the production ``ai_pairing.pair`` and lists the
   entry skips that would now count, with the trade that opened instead, and
2. lists every applied re-entry (``enter``) with the coin's previous trade that day.

Past paper results, not a forecast. Usage: python research/run_exp038.py /path/to/crypto-trader-ops
(clone it with enough history: ``git fetch --depth=3000``).
"""

from __future__ import annotations

import json
import subprocess
import sys
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from typing import Any

from trader.perps.ai_decisions import AiCall, Question
from trader.perps.ai_pairing import pair
from trader.perps.entry_review import skip_refusal
from trader.perps.math import PerpSide

ACCOUNTS = ("paper", "degen", "spot-perps", "main-500", "degen-500", "spot-perps-500",
            "main-hybrid", "top10")  # fmt: skip
Event = dict[str, Any]


def load(repo: str, account: str) -> list[Event]:
    """Every event line the account ever pushed, once each, in time order."""

    def git(*args: str) -> str:
        done = subprocess.run(
            ["git", "-C", repo, *args], capture_output=True, text=True, check=True
        )
        return done.stdout

    path = f"logs/perps-{account}-events.jsonl"
    commits = git("log", "--format=%h", "--diff-filter=AM", "--", path).split()
    blobs = [git("rev-parse", f"{c}:{path}").strip() for c in reversed(commits)]
    # Reason: dicts keep file order, and a flip journals CLOSED and OPENED at the same time.
    lines = {x: 1 for b in dict.fromkeys(blobs) for x in git("cat-file", "-p", b).splitlines()}
    whole = [json.loads(x) for x in lines if x.endswith("}")]
    return sorted(whole, key=lambda e: str(e["at_utc"]))


def trades(events: list[Event]) -> list[Event]:
    """Each position with its net result after fees (partials included)."""
    live: dict[str, Event] = {}
    out: list[Event] = []
    for e in events:
        m, kind = str(e.get("market")), e["event"]
        if kind == "ACCOUNT_STARTED":
            live = {}
        elif kind == "OPENED":
            fee = float(e.get("fee_usd") or 0)
            live[m] = {"m": m, "side": e["side"], "at": e["at_utc"], "net": -fee, "end": None}
            out.append(live[m])
        elif kind in ("CLOSED", "TAKE_PROFIT") and m in live:
            live[m]["net"] += float(e["pnl_usd"]) - float(e["fees_usd"])
            if kind == "CLOSED":
                live.pop(m).update(end=e["at_utc"], why=e["reason"])
    return out


def main(repo: str) -> None:
    """Print both tables."""
    logs = {a: load(repo, a) for a in ACCOUNTS}
    seen = [e for ev in logs.values() for e in ev if e["event"] in ("TA_READ", "AI_DECISION")]
    price: dict[str, list[tuple[datetime, float]]] = defaultdict(list)
    for e in seen:
        if e.get("price"):
            price[e["market"]].append((datetime.fromisoformat(e["at_utc"]), float(e["price"])))
    print("1. Entry skips on flip bars that were dropped as 'repeated coin'")
    tally: Counter[str] = Counter()
    for a, ev in logs.items():
        done = trades(ev)
        bars: dict[tuple[str, str], list[Event]] = defaultdict(list)
        for e in ev:
            if e["event"] == "AI_DECISION":
                bars[e["at_utc"], e["market"]].append(e)
        for (at, m), rows in sorted(bars.items()):
            if not any(r.get("refused") == "repeated coin" for r in rows):
                continue
            side = PerpSide(rows[-1]["side"])
            old = PerpSide.SHORT if side == PerpSide.LONG else PerpSide.LONG
            if not any(
                x["m"] == m and x["side"] == old.value and x["at"] < at and (x["end"] or at) >= at
                for x in done
            ):
                tally["repeated without a flip"] += 1
                continue
            tally["flip bars"] += 1
            qs = [Question(m, "position", old), Question(m, "entry", side)]
            fields = ("action", "skip_basis", "reason")
            calls = [AiCall(market=m, **{k: r.get(k) or None for k in fields if r.get(k)})
                     for r in rows]  # fmt: skip
            for c, q, why in pair(calls, qs):
                if c.action != "skip" or q is None or why:
                    continue
                if skip_refusal(side.value, c.skip_basis, c.reason):
                    tally["skips still refused (ADR-082)"] += 1
                    continue
                tally["skips that now count"] += 1
                t0 = datetime.fromisoformat(at)
                p0 = float(rows[-1]["price"])
                late = min((x for x in price[m] if x[0] >= t0 + timedelta(hours=24)), default=None)
                ok = late is not None and late[0] < t0 + timedelta(hours=26)
                sign = 1 if side == PerpSide.LONG else -1
                move = f"{(late[1] / p0 - 1) * 100 * sign:+.2f}%" if ok and late else "n/a"
                t = next((x for x in done if x["m"] == m and x["at"] == at), None)
                got = "no trade opened" if t is None else f"{t['net']:+.2f} USD"
                got += "" if t is None else f" ({t['why']})" if t["end"] else " (still open)"
                print(f"  {a:15} {at[:16]} {m:5} {side.value:5} 24h move {move:>7}  trade {got}")
                if t is not None and t["end"]:
                    tally["closed trades"] += 1
                    tally["losers"] += t["net"] < 0
                    tally["net cents"] += round(t["net"] * 100)
    print("  ", dict(tally))
    print("2. Applied re-entries and the coin's previous trade that UTC day")
    for a, ev in logs.items():
        done = trades(ev)
        for e in ev:
            if e["event"] != "AI_DECISION" or e["action"] != "enter" or not e["applied"]:
                continue
            at, m = e["at_utc"], e["market"]
            day = [x for x in done if x["m"] == m and x["end"] and x["end"] < at]
            day = [x for x in day if x["end"][:10] == at[:10]]
            new = next((x for x in done if x["m"] == m and x["at"] == at), None)
            before = ", ".join(f"{x['side']} {x['net']:+.2f}" for x in day)
            got = "none" if new is None else f"{new['side']} {new['net']:+.2f} USD"
            print(f"  {a:15} {at[:16]} {m:5} earlier today: {before}  re-entry: {got}")


if __name__ == "__main__":
    main(sys.argv[1])
