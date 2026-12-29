"""``trader audit weekly``: the weekly strategy audit (ADR-074). Paper only.

Run weekly on the server by ``scripts/ops/weekly_audit.sh``. It fetches the latest public
Kraken candles into ``data/candles/kraken/``, replays each running paper perps account's rules
against a few alternatives, and writes ``data/reports/audit/weekly-<day>.json`` and ``.md``.
It never edits a setting, resets a run or places an order.

``trader audit scoreboard`` (ADR-105) compares each AI account with its rules-only copy; the
same script runs it once a day.
"""

from __future__ import annotations

from datetime import UTC, datetime

import typer

from trader.common.paths import configs_root, data_root

from .perps import ACCOUNTS, RETIRED, account_equity_path, account_paths

app = typer.Typer(help="Weekly strategy audit (ADR-074), paper only.", no_args_is_help=True)


@app.command("weekly")
def weekly(
    long_days: int = typer.Option(
        84, "--long-days", help="Window the alternatives are judged on (cut to stored candles)."
    ),
    short_days: int = typer.Option(7, "--short-days", help="'This week'."),
    fetch: bool = typer.Option(
        True, "--fetch/--no-fetch", help="Fetch the latest Kraken candles into the store first."
    ),
    workers: int = typer.Option(0, "--workers", help="Processes for the replays (0: automatic)."),
    account: list[str] = typer.Option(
        [], "--account", help="Only these accounts (default: every running perps account)."
    ),
) -> None:
    """Replay the week against alternatives and write the audit report (paper only)."""
    from trader.perps.audit_replay import refresh_store
    from trader.perps.audit_run import (
        AuditAccount,
        read_jsonl,
        run_audit,
        write_report,
    )
    from trader.perps.candles import PacedFetcher
    from trader.perps.params import PerpsConfigUnresolvedError, load_perps_params
    from trader.perps.session import read_status
    from trader.perps.signals import DEFAULT_SIGNAL
    from trader.ui.data import kraken_public_ohlc

    root = data_root()
    names = account or [a for a in ACCOUNTS if a not in RETIRED]
    unknown = [a for a in names if a not in ACCOUNTS]
    if unknown:
        typer.echo(f"unknown account(s): {', '.join(unknown)}", err=True)
        raise typer.Exit(2)
    accounts = []
    for name in names:
        try:
            params = load_perps_params(configs_root(), file_name=ACCOUNTS[name][0])
        except PerpsConfigUnresolvedError as exc:
            typer.echo(f"{name}: skipped, {exc}", err=True)
            continue
        state, events = account_paths(root, name)
        status = read_status(state) or {}
        accounts.append(
            AuditAccount(
                name=name,
                params=params,
                # Reason: the live run records how it decides; the audit replays the same.
                timeframe=status.get("timeframe") or "4h",
                signal_name=status.get("signal") or DEFAULT_SIGNAL,
                events=read_jsonl(events),
                equity=read_jsonl(account_equity_path(root, name)),
            )
        )
    if fetch:
        coins = sorted({c for a in accounts for c in a.params.markets})
        counts = refresh_store(root, coins, PacedFetcher(kraken_public_ohlc, spacing_s=1.0))
        typer.echo(f"candles stored: {counts}")
    report = run_audit(
        root, accounts, datetime.now(UTC), long_days=long_days, short_days=short_days
    )
    j, m = write_report(root, report)
    typer.echo(f"audit written: {j} and {m}")
    for a in report["accounts"]:
        typer.echo(f"{a['account']}: {a.get('proposal_reason') or a.get('error')}")


@app.command("scoreboard")
def scoreboard() -> None:
    """Compare each AI account with its rules-only copy and write the scoreboard (ADR-105)."""
    from trader.perps import scoreboard as sb
    from trader.perps.ai_authority import SHADOWS

    root = data_root()
    pairs = {name: (ACCOUNTS[name][1], copy) for name, copy in SHADOWS.items()}
    report = sb.build(root / "logs", pairs, datetime.now(UTC))
    j, m = sb.write(report, root / "reports" / "audit")
    typer.echo(f"scoreboard written: {j} and {m}")
