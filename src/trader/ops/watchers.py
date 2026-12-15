"""Watchdog over the watchers (ADR-072): right run on every bot, and every feed reporting.

The health check (ADR-047) already asks "is each container up and did each bot cycle lately".
These checks ask the next questions, which a running container cannot answer by itself:

* Is each bot on the run the repo describes? A bot that came back on old code or an old
  config keeps cycling happily, so only comparing its saved run (config version, starting
  balance, coins) with the config on disk catches it. On 2026-12-15 the bots restarted at
  $2,500 on old code instead of $10,000, and nothing alerted.
* Is each bot still trading? A flat bot that has not opened or closed anything for many hours
  is stuck even though it cycles.
* Did every scheduled feed report? Server feeds leave a file under ``data/``; cloud feeds
  (the daily review, the 4-hourly health check, ...) leave a commit in crypto-trader-ops,
  which the server has cloned for its status push.
* Is anything running that should not be (a retired bot's leftover container)?

Everything here reads files; nothing can place an order, change a setting or restart a
service. The expected feeds and quiet limits live in ``configs/ops/watchers.yaml``.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, Field

from trader.ops.health import EXPECTED_SERVICES, Problem

# Reason: one-off containers (`docker compose run cli ...`) and the live profile are reported
# elsewhere or are expected to come and go; they are never "unexpected".
NOT_SERVICES = frozenset({"cli", "builder", "live"})
# Reason: a fresh run gets one quiet period before "not trading" can fire.
TRADE_EVENTS = frozenset({"OPENED", "CLOSED", "TAKE_PROFIT", "ACCOUNT_STARTED"})
TAIL_BYTES = 2_000_000  # the Moonbot journal grows by every pool it skips; read only its end
MOONBOT_STALE_AFTER = timedelta(minutes=20)  # it writes its summary on every 30 s poll


class Feed(BaseModel):
    """One scheduled job whose output must keep arriving."""

    label: str
    where: Literal["data", "ops_repo"]
    path: str
    max_age_hours: float = Field(gt=0)
    time_field: str | None = None


class WatchConfig(BaseModel):
    """``configs/ops/watchers.yaml``."""

    schema_version: Literal["1.0.0"]
    quiet_hours: dict[str, float] = Field(default_factory=dict)
    feeds: dict[str, Feed] = Field(default_factory=dict)


def load_watch_config(path: Path) -> WatchConfig:
    """
    Load the watcher settings.

    Args:
        path (Path): ``configs/ops/watchers.yaml``.

    Returns:
        WatchConfig: Parsed settings.

    Raises:
        ValueError: If the file is missing or invalid.
    """
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        raise ValueError(f"cannot read {path.name}: {exc}") from exc
    return WatchConfig.model_validate(raw)


@dataclass(frozen=True)
class RunSpec:
    """What a perps account's current run should look like, from its config on disk."""

    version: int
    start_usd: Decimal
    markets: frozenset[str]


def _ts(value: Any) -> datetime | None:
    try:
        return datetime.fromisoformat(str(value)) if value else None
    except ValueError:
        return None


def _dec(value: Any) -> Decimal | None:
    try:
        return Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None


def _age(now: datetime, then: datetime) -> str:
    hours = (now - then).total_seconds() / 3600
    return f"{hours:.1f}h" if hours < 48 else f"{hours / 24:.1f} days"


def check_perps_runs(
    accounts: dict[str, tuple[Path, RunSpec | None]],
) -> tuple[list[Problem], list[dict[str, Any]]]:
    """
    Compare each perps account's saved run with its config on disk.

    Args:
        accounts (dict[str, tuple[Path, RunSpec | None]]): Account name to (state file,
            expected run). ``None`` means the config did not load (reported elsewhere).

    Returns:
        tuple[list[Problem], list[dict[str, Any]]]: Problems and one line per account.
    """
    problems: list[Problem] = []
    rows: list[dict[str, Any]] = []
    for name, (state, spec) in accounts.items():
        if spec is None or not state.exists():
            continue  # Reason: a bad config or missing state already alerts in health.py.
        try:
            meta = json.loads(state.read_text(encoding="utf-8"))["meta"]
        except (OSError, ValueError, KeyError, TypeError):
            continue
        version = meta.get("config_version")
        start = _dec(meta.get("start_equity_usd"))
        markets = frozenset(str(m) for m in meta.get("markets") or ())
        label = f"perps {name}"
        if version != spec.version:
            problems.append(
                Problem(
                    f"run:{name}:version",
                    "alert",
                    f"{label} runs settings v{version} but the repo has v{spec.version}: it is "
                    "probably on old code; rebuild and restart it",
                )
            )
        if start is None or start != spec.start_usd:
            problems.append(
                Problem(
                    f"run:{name}:start",
                    "alert",
                    f"{label} started this run with ${start or 0:,.0f} but its config says "
                    f"${spec.start_usd:,.0f}: the run needs an archive and reset (owner's call)",
                )
            )
        if markets and spec.markets and markets != spec.markets:
            extra, gone = sorted(markets - spec.markets), sorted(spec.markets - markets)
            problems.append(
                Problem(
                    f"run:{name}:markets",
                    "alert",
                    f"{label} trades a different coin list than its config "
                    f"(extra {extra or '-'}, missing {gone or '-'})",
                )
            )
        rows.append(
            {
                "bot": f"perps-{name}",
                "config_version": version,
                "expected_version": spec.version,
                "start_usd": None if start is None else float(start),
                "expected_start_usd": float(spec.start_usd),
            }
        )
    return problems, rows


def check_moonbot(
    state_file: Path,
    summary_file: Path,
    version: int | None,
    start_usd: Decimal | None,
    now: datetime,
    name: str = "moonbot",
) -> tuple[list[Problem], dict[str, Any] | None]:
    """
    Check Moonbot (ADR-069) is alive and on the run its config describes.

    Args:
        state_file (Path): ``data/state/moonbot.json`` (run start and settings version).
        summary_file (Path): ``data/state/moonbot-summary.json`` (rewritten every poll).
        version (int | None): Settings version in ``configs/meme/moonbot.yaml``.
        start_usd (Decimal | None): Its starting balance.
        now (datetime): Current time (aware).
        name (str): ``moonbot`` or a twin such as ``moonbot-500`` (ADR-075); names the
            problem keys and the summary line.

    Returns:
        tuple[list[Problem], dict[str, Any] | None]: Problems and a summary line.
    """
    label = "Moonbot" if name == "moonbot" else f"Moonbot {name.removeprefix('moonbot-')}"
    if not state_file.exists():
        return [Problem(f"{name}:state", "warn", f"{label} has not written its state yet")], None
    try:
        state = json.loads(state_file.read_text(encoding="utf-8"))
        summary = json.loads(summary_file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return [Problem(f"{name}:state", "alert", f"{label} state or summary is unreadable")], None
    problems: list[Problem] = []
    updated = _ts(summary.get("updated_utc"))
    if updated is None or now - updated > MOONBOT_STALE_AFTER:
        problems.append(
            Problem(f"{name}:stale", "alert", f"{label} has not updated since {updated}")
        )
    if version is not None and state.get("version") != version:
        problems.append(
            Problem(
                f"run:{name}:version",
                "alert",
                f"{label} runs settings v{state.get('version')} but the repo has v{version}: "
                "it is probably on old code; rebuild and restart it",
            )
        )
    # Reason: with nothing open, equity minus realised P&L is the balance the run started
    # with; with positions open, unrealised P&L blurs it, so the check waits.
    equity, pnl = _dec(summary.get("equity_usd")), _dec(summary.get("net_pnl_usd") or 0)
    if start_usd and equity is not None and pnl is not None and not summary.get("open"):
        began = equity - pnl
        if abs(began - start_usd) > start_usd * Decimal("0.02"):
            problems.append(
                Problem(
                    f"run:{name}:start",
                    "alert",
                    f"{label}'s run began near ${began:,.0f} but its config says "
                    f"${start_usd:,.0f}: the run needs an archive and reset (owner's call)",
                )
            )
    return problems, {
        "bot": name,
        "config_version": state.get("version"),
        "expected_version": version,
        "run_start": state.get("run_start"),
        "updated_utc": str(updated) if updated else None,
    }


def last_trade_time(events_file: Path) -> datetime | None:
    """
    Time of the newest open, close, take-profit or run start in a bot's event journal.

    Reads both journal shapes: perps (``event``/``at_utc``) and Moonbot (``type``/``ts``).

    Args:
        events_file (Path): The bot's ``*-events.jsonl``.

    Returns:
        datetime | None: Newest such event, or None if none is found.
    """
    try:
        with events_file.open("rb") as fh:
            fh.seek(0, 2)
            fh.seek(max(0, fh.tell() - TAIL_BYTES))
            lines = fh.read().decode("utf-8", errors="replace").splitlines()
    except OSError:
        return None
    for line in reversed(lines):
        try:
            row = json.loads(line)
        except ValueError:
            continue  # Reason: the first line of a tail read is usually cut in half.
        if row.get("event", row.get("type")) in TRADE_EVENTS:
            return _ts(row.get("at_utc") or row.get("ts"))
    return None


def check_trading(
    bots: dict[str, tuple[Path, bool, datetime | None]],
    quiet_hours: dict[str, float],
    now: datetime,
) -> list[Problem]:
    """
    Flag a flat bot that has not opened or closed anything for longer than its limit.

    A bot holding positions is not "quiet": waiting on a stop or a take-profit is normal.

    Args:
        bots (dict[str, tuple[Path, bool, datetime | None]]): Bot name to (event journal, has
            open positions, run start if the journal does not record one).
        quiet_hours (dict[str, float]): Bot name to hours allowed without a trade.
        now (datetime): Current time (aware).

    Returns:
        list[Problem]: One warning per quiet bot.
    """
    out: list[Problem] = []
    for name, (events, has_open, started) in bots.items():
        limit = quiet_hours.get(name)
        if limit is None or has_open:
            continue
        last = last_trade_time(events) if events.exists() else None
        if started is not None and (last is None or started > last):
            last = started
        if last is None or now - last > timedelta(hours=limit):
            since = "ever" if last is None else _age(now, last)
            out.append(
                Problem(
                    f"quiet:{name}",
                    "warn",
                    f"{name} is flat and has not traded for {since} (limit {limit:g}h)",
                )
            )
    return out


def check_unexpected(rows: list[dict[str, Any]]) -> list[Problem]:
    """
    Flag running containers that no current service explains, such as a retired bot's.

    Args:
        rows (list[dict[str, Any]]): Parsed ``docker compose ps --all`` rows.

    Returns:
        list[Problem]: One warning per unexpected running container.
    """
    known = set(EXPECTED_SERVICES) | NOT_SERVICES
    return [
        Problem(
            f"container:extra:{svc}",
            "warn",
            f"{svc} is running but is not a current service (retired?); "
            f"stop it with: docker compose stop {svc} && docker compose rm -f {svc}",
        )
        for r in rows
        if (svc := str(r.get("Service"))) not in known
        and str(r.get("State", "")).lower() == "running"
    ]


def parse_ops_log(text: str) -> list[tuple[datetime, list[str]]]:
    """
    Parse ``git log --name-only --format=@%cI`` output of the crypto-trader-ops clone.

    Args:
        text (str): Command output.

    Returns:
        list[tuple[datetime, list[str]]]: (commit time, files) per commit, newest first.
    """
    commits: list[tuple[datetime, list[str]]] = []
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("@"):
            when = _ts(line[1:])
            if when is not None:
                commits.append((when, []))
        elif line and commits:
            commits[-1][1].append(line)
    return commits


def _data_feed_time(root: Path, feed: Feed) -> datetime | None:
    path = root / feed.path
    if not path.exists():
        return None
    if feed.time_field:
        try:
            return _ts(json.loads(path.read_text(encoding="utf-8")).get(feed.time_field))
        except (OSError, ValueError, AttributeError):
            return None
    return datetime.fromtimestamp(path.stat().st_mtime, tz=UTC)


def check_feeds(
    feeds: dict[str, Feed], data_dir: Path, ops_log: str | None, now: datetime
) -> tuple[list[Problem], list[dict[str, Any]]]:
    """
    Check that every scheduled feed has reported within its limit.

    Args:
        feeds (dict[str, Feed]): Expected feeds.
        data_dir (Path): Server data directory.
        ops_log (str | None): ``git log`` of the crypto-trader-ops clone, None if unreadable.
        now (datetime): Current time (aware).

    Returns:
        tuple[list[Problem], list[dict[str, Any]]]: Problems and one line per feed.
    """
    problems: list[Problem] = []
    rows: list[dict[str, Any]] = []
    commits = parse_ops_log(ops_log) if ops_log else []
    if any(f.where == "ops_repo" for f in feeds.values()) and not commits:
        problems.append(
            Problem(
                "feeds:ops-repo",
                "alert",
                "cannot read the crypto-trader-ops clone, so cloud feeds are unchecked",
            )
        )
    for key, feed in feeds.items():
        if feed.where == "data":
            last = _data_feed_time(data_dir, feed)
        elif not commits:
            continue
        else:
            last = next(
                (t for t, files in commits if any(f.startswith(feed.path) for f in files)),
                None,
            )
        limit = timedelta(hours=feed.max_age_hours)
        if last is None:
            problems.append(
                Problem(f"feed:{key}", "warn", f"{feed.label} has not reported yet ({feed.path})")
            )
        elif now - last > limit:
            problems.append(
                Problem(
                    f"feed:{key}",
                    "alert",
                    f"{feed.label} is silent: last report {_age(now, last)} ago "
                    f"(expected every {feed.max_age_hours:g}h)",
                )
            )
        rows.append(
            {
                "feed": key,
                "label": feed.label,
                "last_utc": last.isoformat() if last else None,
                "max_age_hours": feed.max_age_hours,
            }
        )
    return problems, rows
