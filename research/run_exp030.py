"""EXP-2026-030 (ADR-076): AI calls on positions below 1R against leaving them to the rules.

For every applied ``take_profit``, ``tighten_stop`` or ``close`` that the AI step made on a
position below 1R, compare the slice it changed with holding that slice under the stop it had
before the call, over the next 24 hours. The price path is every price the bots journaled
(``AI_DECISION``, ``OPENED``, ``CLOSED``, ``TAKE_PROFIT``) across the event files given, per
coin: roughly hourly, so a wick between two samples is missed. Old ``OPENED`` lines carry no
stop (before ADR-068); their stop is estimated from 30% of collateral (6% at 1x).

Run: ``python3 research/run_exp030.py <perps-*-events.jsonl ...>``. Past data, not a forecast.
"""

from __future__ import annotations

import json
import sys
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from decimal import Decimal as D
from typing import Any

ACTIONS = ("take_profit", "tighten_stop", "close")
HORIZON = timedelta(hours=24)


def _t(s: str) -> datetime:
    return datetime.fromisoformat(s)


def _stop_estimate(d: dict[str, Any]) -> D:
    lev = D(str(d.get("leverage", "1")))
    pct = D("0.06") if lev <= 1 else D("0.30") / lev
    entry = D(d["entry"])
    return entry * (1 + pct) if d["side"] == "short" else entry * (1 - pct)


def _paths(rows: dict[str, list[dict[str, Any]]]) -> dict[str, list[tuple[datetime, D]]]:
    path: dict[str, list[tuple[datetime, D]]] = defaultdict(list)
    for events in rows.values():
        for d in events:
            px = d.get("price") or d.get("entry") or d.get("exit")
            if d.get("market") and px:
                path[d["market"]].append((_t(d["at_utc"]), D(str(px))))
    for m in path:
        path[m].sort()
    return path


def _exit(fut: list[tuple[datetime, D]], stop: D, sign: D) -> tuple[D, str]:
    """Where a slice held under ``stop`` leaves within the horizon."""
    for _, q in fut:
        if (q - stop) * sign <= 0:
            return stop, "stop"
    return fut[-1][1], "24h"


def main(files: list[str]) -> None:
    rows = {f: [json.loads(line) for line in open(f)] for f in files}
    path = _paths(rows)
    tot: Counter[str] = Counter()
    n: Counter[str] = Counter()
    for f, events in rows.items():
        acct = f.split("/")[-1]
        pos: dict[str, dict[str, Any]] = {}
        gone: dict[str, dict[str, Any]] = {}
        for d in events:
            e, m = d["event"], d.get("market")
            if e == "OPENED":
                stop = D(d["stop_price"]) if d.get("stop_price") else _stop_estimate(d)
                pos[m] = {"side": d["side"], "entry": D(d["entry"]), "size": D(d["size_usd"])}
                pos[m]["stop"] = stop
            elif e == "CLOSED" and m in pos:
                # Reason: an AI close journals CLOSED before its AI_DECISION line.
                gone[m] = pos.pop(m)
            elif e == "TAKE_PROFIT" and m in pos:
                pos[m]["size"] = D(d["remaining_size_usd"])
            elif e == "AI_DECISION" and d.get("applied") and d["action"] in ACTIONS:
                if m not in pos and m in gone:
                    pos[m] = gone.pop(m)
                if m not in pos or not d.get("r_unit"):
                    continue
                p = pos[m]
                sign = D(-1) if p["side"] == "short" else D(1)
                px = D(d["price"])
                r = (px - p["entry"]) * sign / D(d["r_unit"])
                if r >= 1:
                    if d["action"] == "tighten_stop":
                        p["stop"] = D(d["stop_price"])
                    continue
                t0 = _t(d["at_utc"])
                fut = [(ts, q) for ts, q in path[m] if t0 < ts <= t0 + HORIZON]
                if not fut:
                    continue
                held, held_how = _exit(fut, p["stop"], sign)
                if d["action"] == "tighten_stop":
                    part = p["size"]
                    ai_px, ai_how = _exit(fut, D(d["stop_price"]), sign)
                    p["stop"] = D(d["stop_price"])
                else:
                    frac = D(1) if d["action"] == "close" else D(d["close_pct"]) / 100
                    part, ai_px, ai_how = p["size"] * frac, px, "now"
                    p["size"] -= part
                diff = ((ai_px - px) - (held - px)) * sign / px * part
                print(
                    f"{acct:22s} {d['at_utc'][5:16]} {m:5s} {d['action']:12s} r={float(r):+.2f} "
                    f"ai_exit={ai_how:4s} held_exit={held_how:4s} AI-minus-held ${float(diff):+8.2f}"
                )
                tot[acct] += float(diff)
                n[acct] += 1
                if d["action"] == "close":
                    pos.pop(m, None)
    print()
    for k, v in tot.items():
        print(f"{k}: {n[k]} actions, AI vs rules {v:+.2f} USD")
    print("ALL", sum(n.values()), f"{sum(tot.values()):+.2f}")


if __name__ == "__main__":
    main(sys.argv[1:])
