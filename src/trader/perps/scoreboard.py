"""AI scoreboard (ADR-105): each paper account against its rules-only copy. Report only.

A gap "since the start" mixes in losses from before the copies began and changes of the AI's
mode. This compares both accounts over exactly the same bars, trade by trade in R (net P&L
over the opening stop's risk), and says whether the sample is large enough to read:

* **window**: from the later of the AI baseline and the latest AI mode change;
* **matched**: the same coin and side opened within a day in both accounts, AI minus rules;
* **not taken**: the copy's trades the AI account did not take (skipped, or another reason);
  the AI's effect is minus what the copy made;
* **AI only**: trades the copy did not take; the effect is what they made.

One *market event* is one coin, side and UTC day: several trades in it, or the same call on a
$10k account and its $500 twin, count once. Reads event and equity logs; changes nothing.
"""

from __future__ import annotations

import bisect
import json
import math
from collections import Counter, defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from statistics import fmean, stdev
from typing import Any

from .audit_run import read_jsonl
from .trade_log import num, perps_trades

# Pre-registered in ADR-105; not risk values.
PAIR_WITHIN = timedelta(hours=24)  # same coin and side opened this close are the same trade
SAME_BAR = timedelta(minutes=30)  # the copies decide up to 5 minutes after their account
MIN_EVENTS = 20
MIN_DAYS = 10  # different UTC days those events fall on
TARGET_R = 0.2  # the smallest average effect worth acting on
POWER = 2.8  # standard errors for 80% power at a two-sided 5% test (1.96 + 0.84)
MODE_EVENTS = frozenset({"AI_AUTHORITY_REVOKED", "AI_MODE_CHANGED"})
# Two-sided 95% t values by degrees of freedom; 2.1 up to 29, then 2.0.
_T95 = (12.71, 4.30, 3.18, 2.78, 2.57, 2.45, 2.36, 2.31, 2.26)

Row = dict[str, Any]
Key = tuple[str, str, str]  # coin, side, UTC day


@dataclass
class Trade:
    """One round trip; ``r`` is None while it is open or without an opening stop."""

    market: str
    side: str
    opened: datetime
    closed: datetime | None = None
    r: float | None = None
    stamp: tuple[str, str] = ("unknown", "unknown")
    mate: Trade | None = field(default=None, repr=False)

    @property
    def key(self) -> Key:
        """The market event this trade belongs to."""
        return self.market, self.side, self.opened.date().isoformat()


def _t(e: Row) -> datetime:
    return datetime.fromisoformat(e["at_utc"])


def trades(events: list[Row]) -> list[Trade]:
    """Every trade of an event log, closed and still open, oldest first."""
    opens = {(e["market"], e["at_utc"]): e for e in events if e.get("event") == "OPENED"}
    closed = {(t["market"], t["opened_at_utc"]): t for t in perps_trades(events, "")}
    out = []
    for k, o in opens.items():
        stamp = (o.get("code_version", "unknown"), o.get("ai_version", "unknown"))
        trade = Trade(o["market"], o["side"], _t(o), stamp=stamp)
        if (c := closed.get(k)) is not None:
            trade.closed = datetime.fromisoformat(c["closed_at_utc"])
            entry, stop, size = c["entry"], c["stop_at_entry"], c["size_usd"]
            if entry and stop and size and entry != stop:
                trade.r = c["net_pnl_usd"] / (abs(entry - stop) / entry * size)
        out.append(trade)
    return sorted(out, key=lambda x: x.opened)


def pair(ai: list[Trade], rules: list[Trade]) -> None:
    """Match trades one to one: same coin and side, opened within a day, closest first."""
    near = [
        (abs(a.opened - c.opened), i, j)
        for i, a in enumerate(ai)
        for j, c in enumerate(rules)
        if (a.market, a.side) == (c.market, c.side) and abs(a.opened - c.opened) <= PAIR_WITHIN
    ]
    for _, i, j in sorted(near):
        if ai[i].mate is None and rules[j].mate is None:
            ai[i].mate, rules[j].mate = rules[j], ai[i]


def effect(ai: Trade | None, rules: Trade | None) -> float | None:
    """AI minus rules in R for one trade (a side that did not trade made 0); None if open."""
    if (ai is not None and ai.r is None) or (rules is not None and rules.r is None):
        return None
    return (ai.r or 0.0 if ai else 0.0) - (rules.r or 0.0 if rules else 0.0)


def summary(rows: Iterable[tuple[str, float]]) -> Row:
    """
    Count, mean, 95% range of the mean, and whether that is enough to read (ADR-105).

    Readable means at least ``MIN_EVENTS`` separate market events on ``MIN_DAYS`` days and a
    spread small enough to notice an average effect of ``TARGET_R``. It ignores the sign and
    size of the mean, so looking every day cannot turn luck into a "yes".

    Args:
        rows (Iterable[tuple[str, float]]): UTC day and effect in R of each market event.

    Returns:
        Row: ``events``, ``days``, ``mean_r``, ``range95_r``, ``better``, ``worse``,
        ``detectable_r`` and ``readable``.
    """
    per_day: dict[str, list[float]] = defaultdict(list)
    for day, x in rows:
        per_day[day].append(x)
    v = [x for xs in per_day.values() for x in xs]
    n, days = len(v), len(per_day)
    mean = fmean(v) if v else 0.0
    out: Row = {
        "events": n,
        "days": days,
        "mean_r": round(mean, 3) if v else None,
        "range95_r": None,
        "better": sum(x > 0.005 for x in v),
        "worse": sum(x < -0.005 for x in v),
        "detectable_r": None,
        "readable": False,
    }
    if days >= 2:
        # Reason: coins move together, so events of one day are not independent. The standard
        # error clustered by day counts that; the plain one is the floor.
        clustered = sum(sum(x - mean for x in xs) ** 2 for xs in per_day.values())
        se = max(stdev(v) / math.sqrt(n), math.sqrt(days / (days - 1) * clustered) / n)
        half = (_T95[days - 2] if days <= 10 else 2.1 if days <= 30 else 2.0) * se
        out["range95_r"] = [round(mean - half, 3), round(mean + half, 3)]
        out["detectable_r"] = round(POWER * se, 3)
        out["readable"] = n >= MIN_EVENTS and days >= MIN_DAYS and POWER * se <= TARGET_R
    return out


def by_event(rows: Iterable[tuple[str, Key, float]]) -> list[tuple[str, float]]:
    """Day and effect of each market event: summed in an account, averaged across accounts."""
    sums: dict[Key, dict[str, float]] = defaultdict(lambda: defaultdict(float))
    for account, key, x in rows:
        sums[key][account] += x
    return [(key[2], fmean(per.values())) for key, per in sums.items()]


def _is_mode_change(e: Row) -> bool:
    if e.get("event") == "SETTINGS_CHANGED":
        return bool({"ai_decisions", "ai_authority", "ai_mode"} & set(e.get("changed") or {}))
    return e.get("event") in MODE_EVENTS


def _saw_the_newer(seen: float, at: datetime, equity: dict[datetime, float]) -> bool:
    """Whether equity ``seen`` at ``at`` is that bar's own, not the bar before's."""
    bars = sorted(equity)
    i = bisect.bisect_right(bars, at)
    return i < 2 or abs(equity[bars[i - 1]] - seen) <= abs(equity[bars[i - 2]] - seen)


def _after_decisions(revoked: Row, events: list[Row], equity: dict[datetime, float]) -> bool:
    """
    Whether a pull-back came at the end of its cycle, after that bar's trades had opened.

    The guard runs before and after a cycle's decisions. The log order tells which when the
    account opened something; else the return the guard saw does, counted from the newest baseline.
    """
    k = events.index(revoked)
    opened = [
        i
        for i, e in enumerate(events)
        if e.get("event") == "OPENED" and e["at_utc"] == revoked["at_utc"]
    ]
    if opened:
        return opened[0] < k
    based = [e for e in events[:k] if e.get("event") == "AI_AUTHORITY_BASELINE"]
    own = num(revoked.get("own_return_pct"))
    if not based or own is None:
        return False
    return _saw_the_newer(float(based[-1]["equity_usd"]) * (1 + own / 100), _t(revoked), equity)


def _gap(start: Row, ai: dict[datetime, float], rules: dict[datetime, float]) -> Row:
    """
    Both returns and their gap over the shared bars from ``start``, with its noise.

    Counted from the equity of the bar that had just closed: its move is older than ``start``.
    A baseline counts from the equity it names, as the guard does.
    """
    bars, at = sorted(set(ai) & set(rules)), _t(start)
    first = bisect.bisect_right(bars, at) - 1
    if start["event"] == "AI_AUTHORITY_BASELINE" and bars:
        shared = {b: ai[b] for b in bars}
        first -= not _saw_the_newer(float(start["equity_usd"]), at, shared)
    bars = bars[max(first, 0) :]
    if len(bars) < 2:
        return {"error": "no shared bars yet"}
    a, b = ((s[bars[-1]] / s[bars[0]] - 1) * 100 for s in (ai, rules))
    steps = [
        math.log(ai[y] / ai[x]) - math.log(rules[y] / rules[x])
        for x, y in zip(bars, bars[1:], strict=False)
    ]
    sd = stdev(steps) if len(steps) > 1 else 0.0
    return {
        "from_utc": bars[0].isoformat(),
        "to_utc": bars[-1].isoformat(),
        "bars": len(steps),
        "ai_return_pct": round(a, 2),
        "rules_return_pct": round(b, 2),
        "gap_pts": round(a - b, 2),
        "gap_t": round(fmean(steps) / (sd / math.sqrt(len(steps))), 2) if sd else None,
    }


def _call_effect(
    call: Row, ai: list[Trade], rules: list[Trade]
) -> tuple[Trade | None, float | None, str]:
    """The trade one applied call touched, its effect in R, or why there is none."""
    at, action = _t(call), call["action"]
    opens = action in ("skip", "open", "enter")
    own = None
    for x in rules if action == "skip" else ai:
        if (x.market, x.side) != (call["market"], call["side"]):
            continue
        # Reason: skip, open and enter act on an entry of that bar; the others on a held trade.
        if (abs(x.opened - at) <= SAME_BAR) if opens else (
            x.opened <= at and (x.closed is None or at <= x.closed)
        ):  # fmt: skip
            own = x
            break
    if own is None:
        return None, None, "the copy opened nothing on that bar" if action == "skip" else "no trade"
    if own.mate is None and not opens:
        return None, None, "the copy has no such trade"
    got = effect(own.mate, own) if action == "skip" else effect(own, own.mate)
    return own, got, "" if got is not None else "still open"


def account_board(
    events: list[Row], equity: list[Row], c_events: list[Row], c_equity: list[Row]
) -> Row:
    """
    One account against its rules-only copy.

    Args:
        events (list[Row]): The account's event log, oldest first.
        equity (list[Row]): Its per-bar equity log.
        c_events (list[Row]): The copy's event log.
        c_equity (list[Row]): The copy's equity log.

    Returns:
        Row: The account's section; keys starting with ``_`` feed the pooled tables.
    """
    baseline = next((e for e in events if e.get("event") == "AI_AUTHORITY_BASELINE"), None)
    marks = [e for e in events if e.get("event") == "AI_AUTHORITY_BASELINE" or _is_mode_change(e)]
    if baseline is None or not c_events:
        return {"error": "no AI baseline or no rules-only copy yet"}
    start = marks[-1]
    # Reason: a mode change starts the comparison afresh, often in the same cycle; the window
    # then starts with the change, not with the older equity the new baseline names.
    changed = [e for e in marks if _is_mode_change(e) and e["at_utc"] == start["at_utc"]]
    start = changed[-1] if changed else start
    curves = [
        {_t(p): float(p["equity_usd"]) for p in rows if (num(p["equity_usd"]) or 0) > 0}
        for rows in (equity, c_equity)
    ]
    ai, rules = trades(events), trades(c_events)
    pair(ai, rules)
    closes = sorted(curves[0])

    def bar(t: datetime) -> datetime:
        """The bar decided on at ``t``; the copy decides it minutes before or after."""
        i = bisect.bisect_right(closes, t)
        return closes[i - 1] if i else t

    calls = [
        e
        for e in events
        if e.get("event") == "AI_DECISION"
        and e.get("applied")
        and e.get("side")
        and _t(e) >= _t(baseline)
    ]
    skips = [e for e in calls if e["action"] == "skip"]

    def skipped(c: Trade) -> bool:
        return any(
            (e["market"], e["side"]) == (c.market, c.side) and abs(_t(e) - c.opened) <= SAME_BAR
            for e in skips
        )

    def parts(mark: Row) -> dict[str, list[tuple[Trade, float | None]]]:
        first = bar(_t(mark))
        late = mark["event"] == "AI_AUTHORITY_REVOKED" and _after_decisions(mark, events, curves[0])

        def counts(t: Trade) -> bool:
            return bar(t.opened) > first or (bar(t.opened) == first and not late)

        out: dict[str, list[tuple[Trade, float | None]]] = defaultdict(list)
        for a in ai:
            if counts(a) and (a.mate is None or counts(a.mate)):
                out["matched" if a.mate else "ai_only"].append((a, effect(a, a.mate)))
        for c in rules:
            if counts(c) and c.mate is None:
                out["skipped" if skipped(c) else "missed"].append((c, effect(None, c)))
        return out

    now = parts(start)
    done = {k: [(t, x) for t, x in v if x is not None] for k, v in now.items()}
    sections: Row = {}
    for k in ("matched", "skipped", "missed", "ai_only"):
        rows = done.get(k, [])
        sections[k] = {
            "trades": len(rows),
            "open_or_no_stop": len(now.get(k, [])) - len(rows),
            "sum_r": round(sum(x for _, x in rows), 2),
            **summary(by_event(("", t.key, x) for t, x in rows)),
        }
    waits = any(e.get("event") == "APPROVAL_PROPOSED" for e in events)
    total = summary(by_event(("", t.key, x) for v in done.values() for t, x in v))
    if waits:  # Reason: the owner's approval, not the AI, decides whether these trades happen.
        total["readable"] = False
    return {
        "window_from_event": {
            k: start.get(k) for k in ("event", "at_utc", "ai_now", "new", "changed") if start.get(k)
        },  # fmt: skip
        "waits_for_approval": waits,
        "return_gap": _gap(start, *curves),
        "gap_since_baseline": _gap(baseline, *curves),
        **sections,
        "all_trades": total,
        "_calls": [(e["action"], *_call_effect(e, ai, rules)) for e in calls],
        "_parts": [(k, t, x) for k, v in parts(baseline).items() for t, x in v if x is not None],
    }


def build(logs: Path, accounts: dict[str, tuple[str, str]], now: datetime) -> Row:
    """
    The whole scoreboard.

    Args:
        logs (Path): Folder with ``<stem>-events.jsonl`` and ``<stem>-equity.jsonl``.
        accounts (dict[str, tuple[str, str]]): Account to its own and its copy's file stem.
        now (datetime): Report time (UTC).

    Returns:
        Row: Accounts, pooled per-action effects, versions and the rule used.
    """
    boards: dict[str, Row] = {}
    calls: dict[str, list[tuple[str, Trade | None, float | None, str]]] = defaultdict(list)
    pooled: list[tuple[str, Key, float]] = []
    versions: dict[tuple[str, str], list[tuple[str, Key, float]]] = defaultdict(list)
    for name, stems in accounts.items():
        try:
            files = [f"{s}-{kind}.jsonl" for s in stems for kind in ("events", "equity")]
            board = account_board(*(read_jsonl(logs / f) for f in files))
        except Exception as exc:  # noqa: BLE001 - one odd log must not hide the other accounts
            board = {"error": f"{type(exc).__name__}: {str(exc)[:200]}"}
        called, traded = board.pop("_calls", []), board.pop("_parts", [])
        boards[name] = board
        if board.get("waits_for_approval"):
            continue
        for action, trade, x, why in called:
            calls[action].append((name, trade, x, why))
        for kind, t, x in traded:
            pooled.append((name, t.key, x))
            if kind in ("matched", "ai_only"):
                versions[t.stamp].append((name, t.key, x))
    actions = {}
    for action, rows in sorted(calls.items()):
        # Reason: several calls on one trade share its one effect, so a trade counts once.
        touched = {(n, t.key, t.opened): x for n, t, x, _ in rows if t and x is not None}
        actions[action] = {
            "applied_calls": len(rows),
            "not_measured": dict(Counter(why for *_, why in rows if why)),
            **summary(by_event((n, key, x) for (n, key, _), x in touched.items())),
        }
    return {
        "generated_utc": now.isoformat(),
        "rule": {
            "min_events": MIN_EVENTS,
            "min_days": MIN_DAYS,
            "target_r": TARGET_R,
            "power_se": POWER,
        },
        "accounts": boards,
        "all_accounts_since_baseline": summary(by_event(pooled)),
        "actions_since_baseline": actions,
        "versions_since_baseline": [
            {"code_version": c, "ai_version": a, **summary(by_event(rows))}
            for (c, a), rows in versions.items()
        ],
    }


def _cells(s: Row) -> str:
    lo_hi = s["range95_r"]
    rng = "n/a" if lo_hi is None else f"{lo_hi[0]:+.2f} to {lo_hi[1]:+.2f}"
    mean = "n/a" if s["mean_r"] is None else f"{s['mean_r']:+.2f}"
    return f"{s['events']} | {mean} | {rng} | {'yes' if s['readable'] else 'no'}"


def render_markdown(report: Row) -> str:
    """The scoreboard as Markdown."""
    r = report["rule"]
    head = "market events | mean R | 95% range | readable yet?"
    lines = [
        f"# AI scoreboard, {report['generated_utc'][:16]} UTC",
        "",
        "Paper only, report only (ADR-105). Effects are AI minus the rules-only copy in R; a "
        "market event is one coin, side and UTC day, and twin accounts count once.",
        f"Readable = at least {r['min_events']} market events on {r['min_days']} days and a "
        f"spread small enough to notice an average effect of {r['target_r']}R. It does not say "
        "the AI is good or bad.",
        "",
        "## Accounts, since the baseline or the latest AI mode change",
        "",
        f"| account | from (UTC) | AI % | rules % | gap pts | {head} |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    detail = ["", "## Where each account's difference comes from (sum of R, closed trades)", ""]
    for name, a in report["accounts"].items():
        if "error" in a:
            lines.append(f"| {name} | {a['error']} | | | | | | | |")
            continue
        g = a["return_gap"]
        gap = (
            f"{g['error']} | | | "
            if "error" in g
            else f"{g['from_utc'][:16]} | {g['ai_return_pct']} | {g['rules_return_pct']} | "
            f"{g['gap_pts']:+}"
        )
        lines.append(f"| {name} | {gap} | {_cells(a['all_trades'])} |")
        b = a["gap_since_baseline"]
        detail.append(
            f"- {name}: "
            + "; ".join(
                f"{label} {a[k]['trades']} ({a[k]['sum_r']:+}R)"
                for k, label in (
                    ("matched", "matched"),
                    ("skipped", "copy's trades the AI skipped"),
                    ("missed", "copy's trades not taken for another reason"),
                    ("ai_only", "AI-only trades"),
                )
            )
            + f". Gap since the baseline: {b.get('gap_pts', 'n/a')} pts."
            + (" New trades wait for the owner's approval." if a["waits_for_approval"] else "")
        )
    everyone = _cells(report["all_accounts_since_baseline"])
    lines.append(f"| all, since each baseline | | | | | {everyone} |")
    lines += detail
    lines += [
        "",
        "## AI actions, all accounts since each baseline",
        "",
        "Effect of the trades each applied call touched. Two kinds of call on one trade share "
        "its effect, so do not add the rows up.",
        "",
        f"| action | applied calls | measured {head} | calls not measured |",
        "|---|---|---|---|---|---|---|",
    ]
    for action, s in report["actions_since_baseline"].items():
        why = "; ".join(f"{k} {n}" for k, n in s["not_measured"].items()) or "none"
        lines.append(f"| {action} | {s['applied_calls']} | {_cells(s)} | {why} |")
    lines += [
        "",
        "## By version (trades the AI accounts opened)",
        "",
        f"| code | AI setup | {head} |",
        "|---|---|---|---|---|---|",
    ]
    for v in report["versions_since_baseline"]:
        lines.append(f"| {v['code_version']} | {v['ai_version']} | {_cells(v)} |")
    return "\n".join(lines) + "\n"


def write(report: Row, folder: Path) -> tuple[Path, Path]:
    """Write ``scoreboard.json`` and ``.md`` into ``folder``, each replaced in one step."""
    folder.mkdir(parents=True, exist_ok=True)
    out = folder / "scoreboard.json", folder / "scoreboard.md"
    texts = json.dumps(report, indent=1), render_markdown(report)
    # Reason: the json goes last; its date tells weekly_audit.sh that today's run is done.
    for path, text in reversed(list(zip(out, texts, strict=True))):
        tmp = path.with_suffix(".tmp")
        tmp.write_text(text, encoding="utf-8")
        tmp.replace(path)
    return out
