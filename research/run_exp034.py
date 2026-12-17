"""EXP-2026-034: which guard on the AI's entry skips holds up on the graded history?

The AI panel may veto ("skip") an entry the trend rule is about to open (ADR-059). From
Dec 15 to Dec 17 2026 the $10k bots' skips were graded 3 right / 23 wrong. This replays every
run of consecutive skips (an "episode": one bot, coin and side, as in EXP-2026-032) under
guards that code could enforce, and scores each episode in R the same way EXP-2026-032 does:
an entry the guard lets through is held under the bot's usual stop distance until the stop or
the mark time; the account's real later entry (if any) is scored to the same mark.

Guards (a guard "refuses" a skip, so the rule enters at that bar's price):

* ``actual``    what happened;
* ``no_veto``   every skip refused (the AI can never block an entry);
* ``capK``      the AI may skip one entry at most K bars in a row;
* ``breaker``   per bot, a skip is refused while the bot's last ``W`` decisive graded skips
                (grades already journaled at decision time, so no look-ahead) are right less
                than ``P`` of the time with at least ``N`` decisive grades;
* ``breaker+cap2`` both;
* ``no_direction`` an estimate of the new entry prompt's main rule: skips whose stated reason
                argues with the trend rule's direction (longer trend, SMA200, macro risk-off,
                downtrend) are refused; skips about entry location (chasing, bounce, thin book,
                an imminent event) still stand. Keyword-based, so only a rough guide;
* ``no_event``  a broader estimate of the new entry prompt: skips whose stated reason is a scheduled
                macro event, the macro regime or the longer trend (things the prompt now says
                are not reasons) are refused. Keyword-based, so only a rough guide.

It also counts the graded skip calls each guard would still have applied (right / wrong).
Run: ``python3 research/run_exp034.py <mark_utc> <perps-*-events.jsonl ...>``.
Past data, not a forecast: about 20 episodes over two days, so differences of 1-2R are noise.
"""

from __future__ import annotations

import json
import re
import statistics
import sys
from collections import defaultdict
from collections.abc import Callable
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

BAR_HOURS = {"paper": 4, "spot-perps": 4, "main-500": 4, "spot-perps-500": 4}
TEN_K = {"paper", "degen", "spot-perps"}
# Reasons that argue with the rule's direction, per side of the skipped entry.
DIRECTION = {
    "long": re.compile(
        r"SMA ?200|counter[- ]trend|against (the )?(longer |longer-term )?trend|risk[_ -]off|"
        r"downtrend|down-trending|trending_down|lower highs",
        re.IGNORECASE,
    ),
    "short": re.compile(
        r"counter[- ]trend|against (the )?(longer |longer-term )?trend|risk[_ -]on|uptrend|"
        r"trending_up|higher lows|above (the )?SMA ?200",
        re.IGNORECASE,
    ),
}


def _against(e: dict[str, Any]) -> bool:
    return bool(DIRECTION[e["side"]].search(e.get("reason") or ""))


NOT_A_REASON = re.compile(
    r"PPI|CPI|FOMC|retail sales|BoE|ECB|BoJ|event|SMA ?200|counter-trend|risk[_ -]off|macro",
    re.IGNORECASE,
)


def _t(s: str) -> datetime:
    return datetime.fromisoformat(s)


def _bot(path: str) -> str:
    return Path(path).name.removeprefix("perps-").removesuffix("-events.jsonl")


def _prices(rows: dict[str, list[dict[str, Any]]]) -> dict[str, list[tuple[datetime, float]]]:
    out: dict[str, list[tuple[datetime, float]]] = defaultdict(list)
    for events in rows.values():
        for e in events:
            px = e.get("price") or e.get("entry")
            if e.get("market") and px and e.get("event") in ("AI_DECISION", "OPENED"):
                out[e["market"]].append((_t(e["at_utc"]), float(px)))
    for m in out:
        out[m].sort()
    return out


def _score(
    path: list[tuple[datetime, float]],
    t0: datetime,
    entry: float,
    stop_pct: float,
    side: str,
    mark: datetime,
) -> float:
    """R from ``entry`` at ``t0`` to the stop or the last price at or before ``mark``."""
    sign = 1.0 if side == "long" else -1.0
    stop = entry * (1 - sign * stop_pct)
    last = entry
    for t, p in path:
        if t <= t0 or t > mark:
            continue
        if (p - stop) * sign <= 0:
            return -1.0
        last = p
    return (last - entry) * sign / (entry * stop_pct)


Guard = Callable[
    [dict[str, Any], int, list[str]], bool
]  # (skip, index in episode, known) -> refuse


def _breaker(window: int, min_n: int, share: float) -> Guard:
    def refuse(_: dict[str, Any], __: int, known: list[str]) -> bool:
        last = known[-window:]
        return len(last) >= min_n and last.count("right") / len(last) < share

    return refuse


def _guards() -> dict[str, Guard]:
    br = _breaker(8, 4, 0.4)
    return {
        "actual": lambda e, k, kn: False,
        "no_veto": lambda e, k, kn: True,
        "cap1": lambda e, k, kn: k >= 1,
        "cap2": lambda e, k, kn: k >= 2,
        "breaker": br,
        "breaker+cap2": lambda e, k, kn: k >= 2 or br(e, k, kn),
        "no_event": lambda e, k, kn: bool(NOT_A_REASON.search(e.get("reason") or "")),
        "no_direction": lambda e, k, kn: _against(e),
        "no_direction+cap3": lambda e, k, kn: k >= 3 or _against(e),
    }


def main(mark_s: str, files: list[str]) -> None:
    mark = _t(mark_s)
    rows = {f: [json.loads(line) for line in open(f) if line.strip()] for f in files}
    path = _prices(rows)
    guards = _guards()
    tot: dict[str, dict[str, float]] = {g: defaultdict(float) for g in guards}
    calls: dict[str, dict[str, int]] = {g: defaultdict(int) for g in guards}
    for f, events in rows.items():
        bot = _bot(f)
        group = "10k" if bot in TEN_K else "500"
        gap = timedelta(hours=BAR_HOURS.get(bot, 1) * 2 + 0.5)
        stops: dict[tuple[str, str], list[float]] = defaultdict(list)
        for e in events:
            if e.get("event") == "OPENED" and e.get("stop_price"):
                en, st = float(e["entry"]), float(e["stop_price"])
                stops[(e["market"], e["side"])].append(abs(st - en) / en)
        every = [x for v in stops.values() for x in v]
        default = statistics.median(every) if every else 0.06
        # grade of each skip call, keyed by decision time + market
        grade = {
            (g["decided_utc"], g["market"]): g
            for g in events
            if g.get("event") == "AI_DECISION_GRADED" and g.get("action") == "skip"
        }
        graded_at = sorted(
            (_t(g["at_utc"]), g["verdict"]) for g in grade.values() if g["verdict"] != "neutral"
        )
        skips = [
            e
            for e in events
            if e.get("event") == "AI_DECISION"
            and e.get("action") == "skip"
            and e.get("applied")
            and e.get("price")
        ]
        eps: list[list[dict[str, Any]]] = []
        for e in skips:
            for ep in eps:
                last = ep[-1]
                if (last["market"], last["side"]) == (e["market"], e["side"]) and _t(
                    e["at_utc"]
                ) - _t(last["at_utc"]) <= gap:
                    ep.append(e)
                    break
            else:
                eps.append([e])
        for ep in eps:
            m, side = ep[0]["market"], ep[0]["side"]
            sp = statistics.median(stops.get((m, side)) or [default])
            end = _t(ep[-1]["at_utc"])
            opened = next(
                (
                    e
                    for e in events
                    if e.get("event") == "OPENED"
                    and e["market"] == m
                    and e["side"] == side
                    and end < _t(e["at_utc"]) <= end + gap
                ),
                None,
            )
            actual = (
                _score(path[m], _t(opened["at_utc"]), float(opened["entry"]), sp, side, mark)
                if opened
                else 0.0
            )
            line = []
            for name, refuse in guards.items():
                r = actual
                for k, e in enumerate(ep):
                    known = [v for t, v in graded_at if t <= _t(e["at_utc"])]
                    if refuse(e, k, known):
                        r = _score(path[m], _t(e["at_utc"]), float(e["price"]), sp, side, mark)
                        break
                    g = grade.get((e["at_utc"], m))
                    if g:
                        calls[name][g["verdict"]] += 1
                tot[name][group] += r
                line.append(f"{name}={r:+.2f}")
            print(
                f"{bot:15s} {m:5s} {side:5s} n={len(ep):2d} {ep[0]['at_utc'][5:16]} "
                + " ".join(line)
            )
    print(
        f"\nmarked at {mark_s}; total R by guard (difference vs actual), and graded skip calls"
        " the guard still applies (right/wrong/neutral):"
    )
    a = tot["actual"]
    for name in guards:
        t = tot[name]
        c = calls[name]
        print(
            f"  {name:13s} $10k {t['10k']:+6.2f}R ({t['10k'] - a['10k']:+.2f})  "
            f"twins {t['500']:+6.2f}R ({t['500'] - a['500']:+.2f})  "
            f"all {t['10k'] + t['500']:+6.2f}R ({t['10k'] + t['500'] - a['10k'] - a['500']:+.2f})"
            f"   calls {c['right']}/{c['wrong']}/{c['neutral']}"
        )


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2:])
