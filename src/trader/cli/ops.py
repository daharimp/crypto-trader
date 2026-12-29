"""``trader ops health``: read-only bot health check for the server watchdog (ADR-047).

The watchdog script (``scripts/ops/watchdog.sh``) saves ``docker compose ps`` and recent logs
under ``data/ops/`` and runs this command in the ``cli`` container. It writes
``data/ops/health.json`` and, with ``--alert``, sends de-duplicated alerts to the owner's
phone. It never restarts a service, edits a setting or places an order.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import typer

from trader.common.paths import configs_root, data_root
from trader.ops.health import (
    Problem,
    alerts_to_send,
    build_snapshot,
    check_containers,
    check_logs,
    check_meme_recorder,
    check_perps,
    check_spot,
    parse_compose_ps,
)
from trader.ops.watchers import (
    RunSpec,
    check_feeds,
    check_moonbot,
    check_perps_runs,
    check_trading,
    check_unexpected,
    load_watch_config,
)

app = typer.Typer(help="Server health checks (ADR-047).", no_args_is_help=True)


def _stop_pct(config_file: str) -> Any:
    from trader.perps.params import load_perps_params

    return load_perps_params(configs_root(), file_name=config_file).stop_loss_pct_of_collateral


def _run_spec(config_file: str) -> RunSpec | None:
    from trader.perps.params import load_perps_params

    try:
        p = load_perps_params(configs_root(), file_name=config_file)
    except Exception:  # noqa: BLE001 - a config that does not load already alerts in check_perps
        return None
    return RunSpec(p.version, p.starting_collateral_usd, frozenset(p.markets))


def _moonbot_spec(name: str = "moonbot") -> tuple[int | None, Any]:
    from trader.meme.params import load_moonbot_params

    try:
        p = load_moonbot_params(configs_root() / "meme" / f"{name}.yaml")
    except Exception:  # noqa: BLE001 - Moonbot exits 3 on a bad config; its container alerts
        return None, None
    return p.version, p.starting_balance_usd


def _has_open(state: Path, key: str) -> bool:
    try:
        d = json.loads(state.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return True  # Reason: unreadable state alerts elsewhere; never call it "quiet" too.
    holder = d.get("account", d) if key == "positions" else d
    return bool(holder.get(key))


def run_watchers(
    rows: list[dict[str, Any]], ops_log: Path | None, now: datetime
) -> tuple[list[Problem], dict[str, Any]]:
    """
    Run the watchdog-over-the-watchers checks (ADR-072).

    Args:
        rows (list[dict[str, Any]]): Parsed container rows (empty when not given).
        ops_log (Path | None): Saved ``git log`` of the crypto-trader-ops clone.
        now (datetime): Current time.

    Returns:
        tuple[list[Problem], dict[str, Any]]: Problems and the snapshot's ``watchers`` block.
    """
    from trader.cli.meme import MOONBOT_ACCOUNTS, MOONBOT_RETIRED, moonbot_files, moonbot_name
    from trader.cli.perps import ACCOUNTS, RETIRED, account_paths

    root = data_root()
    try:
        cfg = load_watch_config(configs_root() / "ops" / "watchers.yaml")
    except ValueError as exc:
        return [Problem("watchers:config", "alert", f"watcher settings: {exc}")], {}
    live = {n: c for n, c in ACCOUNTS.items() if n not in RETIRED}
    problems, runs = check_perps_runs(
        {n: (account_paths(root, n)[0], _run_spec(c[0])) for n, c in live.items()}
    )
    bots: dict[str, tuple[Path, bool, datetime | None]] = {}
    for name in live:
        state, events = account_paths(root, name)
        bots[name] = (events, _has_open(state, "positions"), None)
    moons: list[dict[str, Any]] = []
    for account in MOONBOT_ACCOUNTS:
        if account in MOONBOT_RETIRED:
            continue  # Reason: a stopped account never updates again (ADR-103)
        moon_name = moonbot_name(account)
        state_file, summary_file, log_file = moonbot_files(root, account)
        version, start = _moonbot_spec(moon_name)
        moon_problems, moon = check_moonbot(
            state_file, summary_file, version, start, now, name=moon_name
        )
        problems += moon_problems
        moons += [moon] if moon else []
        bots[moon_name] = (
            log_file,
            _has_open(summary_file, "open"),
            _ts((moon or {}).get("run_start")),
        )
    problems += check_trading(bots, cfg.quiet_hours, now)
    problems += check_unexpected(rows)
    feed_problems, feeds = check_feeds(
        cfg.feeds, root, None if ops_log is None else _read(ops_log), now
    )
    problems += feed_problems
    return problems, {"runs": runs + moons, "feeds": feeds}


def _ts(value: Any) -> datetime | None:
    try:
        return datetime.fromisoformat(str(value)) if value else None
    except ValueError:
        return None


def _read(path: Path | None) -> str | None:
    if path is None:
        return None
    try:
        return path.read_text(encoding="utf-8")
    except OSError:
        return None


def run_checks(
    containers: Path | None, logs: Path | None, now: datetime
) -> tuple[list[Problem], list[dict[str, Any]], list[dict[str, Any]]]:
    """
    Run every check.

    Args:
        containers (Path | None): Saved ``docker compose ps --format json`` output.
        logs (Path | None): Saved recent ``docker compose logs`` output.
        now (datetime): Current time.

    Returns:
        tuple: Problems, account summaries, and parsed container rows.
    """
    from trader.cli.perps import ACCOUNTS, RETIRED, account_paths
    from trader.risk.controls import PersistedKillSwitch

    problems: list[Problem] = []
    rows: list[dict[str, Any]] = []
    if containers is not None:
        text = _read(containers)
        try:
            if text is None:
                raise ValueError("missing")
            rows = parse_compose_ps(text)
            problems += check_containers(rows)
        except ValueError:
            problems.append(Problem("containers:unknown", "alert", "container list unreadable"))
    if logs is not None:
        problems += check_logs(_read(logs) or "")
    root = data_root()
    spot_problems, spot = check_spot(root, now)
    accounts = {
        name: (account_paths(root, name)[0], cfg[0])
        for name, cfg in ACCOUNTS.items()
        if name not in RETIRED
    }
    perps_problems, perps = check_perps(accounts, _stop_pct, now)
    problems += spot_problems + perps_problems
    problems += check_meme_recorder(root / "state" / "meme-recorder.json", now)
    if PersistedKillSwitch().is_engaged():
        problems.append(Problem("killswitch", "alert", "the kill switch is engaged"))
    return problems, spot + perps, rows


@app.command("health")
def health(
    containers: Path | None = typer.Option(None, help="docker compose ps --format json output."),
    logs: Path | None = typer.Option(None, help="Recent docker compose logs output."),
    commit: str = typer.Option("", help="Deployed git commit, recorded in the snapshot."),
    ops_log: Path | None = typer.Option(
        None, help="git log --name-only --format=@%cI of the crypto-trader-ops clone."
    ),
    alert: bool = typer.Option(False, help="Send new or changed problems to the phone."),
    remind_hours: float = typer.Option(12.0, help="Repeat a lasting problem this often."),
) -> None:
    """Check the paper bots and write data/ops/health.json; optionally alert on problems."""
    now = datetime.now(UTC)
    problems, summaries, rows = run_checks(containers, logs, now)
    watch_problems, watchers = run_watchers(rows, ops_log, now)
    problems += watch_problems
    out_dir = data_root() / "ops"
    out_dir.mkdir(parents=True, exist_ok=True)
    snapshot = build_snapshot(
        problems,
        summaries,
        now,
        commit=commit or None,
        watchers=watchers,
        containers=[
            {k: r.get(k) for k in ("Service", "State", "Status", "ExitCode")} for r in rows
        ],
    )
    (out_dir / "health.json").write_text(json.dumps(snapshot, indent=2), encoding="utf-8")
    if alert:
        from trader.session.alerts import Alerter

        state_file = out_dir / "watchdog-state.json"
        previous = json.loads(state_file.read_text()) if state_file.exists() else {}
        messages, state = alerts_to_send(previous, problems, now, timedelta(hours=remind_hours))
        if messages:
            Alerter.from_env("[watchdog]").send("\n".join(messages))
        state_file.write_text(json.dumps(state, indent=2), encoding="utf-8")
    status = "OK" if snapshot["ok"] else "PROBLEMS"
    typer.echo(f"{status}: {len(problems)} finding(s)")
    for p in problems:
        typer.echo(f"  {p.severity}: {p.message}")
