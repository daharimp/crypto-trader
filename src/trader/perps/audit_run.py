"""Run the weekly strategy audit and write its report (ADR-074). Paper only.

Reads the accounts' settings, event and equity logs and the stored candles; writes
``data/reports/audit/weekly-<day>.json`` and ``.md``, which the hourly status push copies to
the ops repo. It never writes a settings file, never resets a run and never places an order.
"""

from __future__ import annotations

import json
import os
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

from . import weekly_audit as wa
from .audit_replay import AsOfFeed, ReplayResult, Rows, Variant, load_store, replay, variants
from .params import PerpsParams

# Reason: each replay is single-threaded and takes about a minute on 84 days of 4h bars; the
# server's bots are idle between bars, so the alternatives share a few cores.
DEFAULT_WORKERS = max(1, min(4, (os.cpu_count() or 2) - 1))


@dataclass(frozen=True)
class AuditAccount:
    """One paper account to audit."""

    name: str
    params: PerpsParams
    timeframe: str
    signal_name: str
    events: list[dict[str, Any]]
    equity: list[dict[str, Any]]


def read_jsonl(path: Path) -> list[dict[str, Any]]:
    """JSON lines of a file, skipping unreadable ones (a missing file is empty)."""
    if not path.exists():
        return []
    out = []
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            out.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return out


def earliest_start(
    series: dict[tuple[str, str], Rows], coins: list[str], timeframe: str
) -> datetime | None:
    """
    First time every coin has a warm-up behind it: 200 4h candles, and a day of 1h candles
    for an hourly account (a 4h account reads 1h candles only for the forming price).

    Args:
        series (dict[tuple[str, str], Rows]): Stored candles.
        coins (list[str]): The account's coins.
        timeframe (str): The account's decision timeframe.

    Returns:
        datetime | None: That time, or None when a coin has no candles.
    """
    firsts = []
    for c in coins:
        h1, h4 = series.get((c, "1h")), series.get((c, "4h"))
        if not h4 or (timeframe == "1h" and not h1):
            return None
        first = h4[min(200, len(h4) - 1)][0]
        if timeframe == "1h" and h1:
            first = max(first, h1[0][0] + 86_400_000)
        firsts.append(first)
    return datetime.fromtimestamp(max(firsts) / 1000, tz=UTC)


def _replay_variant(
    args: tuple[Variant, AsOfFeed, datetime, datetime, str, str],
) -> ReplayResult:
    v, feed, start, end, timeframe, signal_name = args
    return replay(v.name, v.params, feed, start, end, timeframe=timeframe, signal_name=signal_name)


def audit_account(
    acct: AuditAccount,
    series: dict[tuple[str, str], Rows],
    now: datetime,
    long_days: int,
    short_days: int,
    workers: int = 1,
) -> dict[str, Any]:
    """
    Audit one account: actual week, rules-only replay, alternatives, after-exit checks.

    Args:
        acct (AuditAccount): The account.
        series (dict[tuple[str, str], Rows]): Stored candles of (at least) its coins.
        now (datetime): Audit time (UTC).
        long_days (int): Length of the window the alternatives are judged on.
        short_days (int): "This week".
        workers (int): Processes for the alternatives' replays (1 runs them in this one).

    Returns:
        dict[str, Any]: The account's section of the report.
    """
    coins = list(acct.params.markets)
    feed = AsOfFeed({k: v for k, v in series.items() if k[0] in coins})
    end = min(now, feed.last_time(coins) or now)
    first = earliest_start(series, coins, acct.timeframe)
    out: dict[str, Any] = {
        "account": acct.name,
        "config_version": acct.params.version,
        "timeframe": acct.timeframe,
        "signal": acct.signal_name,
        "coins": coins,
    }
    if first is None or first >= end - timedelta(days=1):
        out["error"] = "not enough stored candles to replay"
        return out
    started = wa.run_start(acct.events)
    week_from = wa.window(end, short_days, started)
    actual = wa.actual_week(acct.name, acct.events, acct.equity, week_from, end)
    trades = actual.pop("trades")
    rules_from = max(week_from, first)
    rules = replay(
        "rules_only", acct.params, feed, rules_from, end,
        timeframe=acct.timeframe, signal_name=acct.signal_name,
    )  # fmt: skip
    rules_row = wa.variant_row("rules_only", "", rules, rules_from)
    out["week"] = {"from_utc": week_from.isoformat(), "to_utc": end.isoformat()}
    out["actual"] = actual
    out["rules_only_replay"] = {
        "from_utc": rules_from.isoformat(),
        "starts_flat_with_run": started is not None and started >= rules_from - timedelta(hours=4),
        **{k: rules_row[k] for k in ("return_pct", "max_drawdown_pct", "closed_trades")},
        "win_rate_pct": rules_row["win_rate_pct"],
    }
    if "return_pct" in actual:
        out["ai_and_timing_effect_pts"] = str(
            Decimal(actual["return_pct"]) - rules_row["return_pct"]
        )
    checks = []
    for t in trades:
        c = wa.after_exit(t, series.get((t["market"], "1h"), []))
        checks.append({k: t[k] for k in ("market", "side", "closed_at_utc", "exit_reason")} | c)
    out["after_exit"] = {"summary": wa.after_exit_summary(checks), "trades": checks}
    long_from = max(end - timedelta(days=long_days), first)
    alts = variants(acct.params)
    jobs = [(v, feed, long_from, end, acct.timeframe, acct.signal_name) for v in alts]
    if workers > 1:
        with ProcessPoolExecutor(max_workers=workers) as pool:
            results = list(pool.map(_replay_variant, jobs))
    else:
        results = [_replay_variant(j) for j in jobs]
    mid = long_from + (end - long_from) / 2
    week = end - timedelta(days=short_days)
    rows = [
        wa.variant_row(v.name, v.change, r, week, mid) for v, r in zip(alts, results, strict=True)
    ]
    best, why = wa.pick(rows)
    out["long_window"] = {
        "from_utc": long_from.isoformat(),
        "days": round((end - long_from) / timedelta(days=1), 1),
    }
    out["alternatives"] = rows
    out["proposal"] = best
    out["proposal_reason"] = why
    return out


def run_audit(
    data_root: Path,
    accounts: list[AuditAccount],
    now: datetime,
    *,
    long_days: int = 84,
    short_days: int = 7,
    workers: int = 1,
) -> dict[str, Any]:
    """
    Audit every account plus Moonbot's week, and return the report.

    Args:
        data_root (Path): Data directory (stored candles, Moonbot's journal).
        accounts (list[AuditAccount]): Paper perps accounts.
        now (datetime): Audit time (UTC).
        long_days (int): Window for judging alternatives.
        short_days (int): "This week".
        workers (int): Processes for the alternatives' replays.

    Returns:
        dict[str, Any]: The whole report.
    """
    coins = sorted({c for a in accounts for c in a.params.markets})
    series = load_store(data_root, coins)
    report: dict[str, Any] = {
        "generated_utc": now.isoformat(),
        "rule": {
            "min_gain_pts": str(wa.MIN_GAIN_PTS),
            "min_trades": wa.MIN_TRADES,
            "max_extra_drawdown_pts": str(wa.MAX_EXTRA_DD_PTS),
            "long_days": long_days,
            "short_days": short_days,
            "after_exit_hours": wa.AFTER_HOURS,
        },
        "accounts": [
            audit_account(a, series, now, long_days, short_days, workers) for a in accounts
        ],
    }
    moon = read_jsonl(data_root / "logs" / "moonbot-events.jsonl")
    report["moonbot"] = wa.moonbot_week(moon, now - timedelta(days=short_days), now)
    return report


def _fmt(x: Any) -> str:
    return "n/a" if x is None else str(x)


def render_markdown(report: dict[str, Any]) -> str:
    """The report as Markdown for the ops repo and the weekly review."""
    r = report["rule"]
    lines = [
        f"# Weekly strategy audit, {report['generated_utc'][:10]}",
        "",
        "Rules-only replays of the real bot code over stored Kraken candles (ADR-074). "
        "Paper only; nothing here changed a setting.",
        f"Rule: propose one alternative only if it beats the current settings by "
        f"{r['min_gain_pts']}+ points over up to {r['long_days']} days, is not worse over the "
        f"last {r['short_days']} or in either half, has {r['min_trades']}+ trades and at most "
        f"{r['max_extra_drawdown_pts']} points deeper drawdown.",
    ]
    for a in report["accounts"]:
        lines += ["", f"## {a['account']} (v{a['config_version']}, {a['timeframe']})", ""]
        if "error" in a:
            lines.append(f"Skipped: {a['error']}.")
            continue
        act, rul = a["actual"], a["rules_only_replay"]
        lines += [
            f"- Actual week: {_fmt(act.get('return_pct'))}%, {act['closed_trades']} closed, "
            f"win rate {_fmt(act['win_rate_pct'])}%, net ${act['net_pnl_usd']}, "
            f"exits {act['exit_reasons'] or '{}'}",
            f"- Rules only from {rul['from_utc'][:16]}: {rul['return_pct']}%, "
            f"{rul['closed_trades']} closed"
            + ("" if rul["starts_flat_with_run"] else " (replay starts flat, live did not)"),
            f"- AI step and live timing: {_fmt(a.get('ai_and_timing_effect_pts'))} points",
            f"- After the exit ({r['after_exit_hours']}h): {a['after_exit']['summary'] or 'none'}",
            "",
            f"Alternatives over {a['long_window']['days']} days:",
            "",
            "| alternative | return % | 1st half % | 2nd half % | this week % | max DD % "
            "| trades | win % | passes |",
            "|---|---|---|---|---|---|---|---|---|",
        ]
        for v in a["alternatives"]:
            lines.append(
                f"| {v['name']} | {v['return_pct']} | {_fmt(v.get('first_half_return_pct'))} | "
                f"{_fmt(v.get('second_half_return_pct'))} | {v['week_return_pct']} | "
                f"{v['max_drawdown_pct']} | {v['closed_trades']} | {_fmt(v['win_rate_pct'])} | "
                f"{'yes' if v.get('passes_rule') else '-'} |"
            )
        lines += ["", f"**Proposal:** {a['proposal_reason']}"]
    m = report["moonbot"]
    lines += [
        "",
        "## Moonbot",
        "",
        f"- {m['closed_trades']} closed, win rate {_fmt(m['win_rate_pct'])}%, "
        f"net ${m['net_pnl_usd']}, rugs {m['rugs']}, exits {m['exit_reasons'] or '{}'}",
        f"- Skipped entries by reason: {m['skipped'] or '{}'}",
    ]
    return "\n".join(lines) + "\n"


def write_report(data_root: Path, report: dict[str, Any]) -> tuple[Path, Path]:
    """Write ``reports/audit/weekly-<day>.json`` and ``.md``; return both paths."""
    day = report["generated_utc"][:10]
    folder = data_root / "reports" / "audit"
    folder.mkdir(parents=True, exist_ok=True)
    j, m = folder / f"weekly-{day}.json", folder / f"weekly-{day}.md"
    j.write_text(json.dumps(report, indent=1, default=str), encoding="utf-8")
    m.write_text(render_markdown(report), encoding="utf-8")
    return j, m
