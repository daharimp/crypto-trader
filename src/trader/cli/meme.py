"""``trader meme record|status``: the meme coin data recorder (ADR-066). Records, never trades."""

from __future__ import annotations

import json
import shutil
import signal
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import typer
from pydantic import ValidationError

from trader.common.paths import configs_root, data_root
from trader.meme.recorder import EventLog, Recorder, load_settings
from trader.meme.sources import RateLimiter, Sources

from .common import EXIT_BLOCKED

app = typer.Typer(help="Meme coin data recorder, read-only (ADR-066).", no_args_is_help=True)

STATE_FILE = ("state", "meme-recorder.json")
EVENTS_DIR = ("meme", "recorder")


def state_path(root: Path) -> Path:
    """Where the recorder keeps its state under the data root."""
    return root.joinpath(*STATE_FILE)


@app.command("record")
def record(
    config: Path = typer.Option(None, help="Settings file (default configs/meme/recorder.yaml)."),
    cycles: int = typer.Option(0, help="Stop after this many cycles (0 = run until stopped)."),
) -> None:
    """Record new Solana meme coins: pools, snapshots, safety reports and buyer wallets."""
    path = config or configs_root() / "meme" / "recorder.yaml"
    try:
        settings = load_settings(path)
    except (OSError, ValidationError, TypeError) as exc:
        typer.echo(f"meme recorder settings unusable ({path}): {exc}")
        raise typer.Exit(EXIT_BLOCKED) from exc
    root = data_root()
    rec = Recorder(
        settings,
        Sources(RateLimiter(settings.rate_gaps_s)),
        state_path(root),
        EventLog(root.joinpath(*EVENTS_DIR)),
    )
    stop = {"now": False}

    def _stop(*_: Any) -> None:
        stop["now"] = True

    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)
    typer.echo(
        f"[meme recorder] started: tracking {len(rec.state['pools'])} pools; read-only, "
        "no wallet, no orders"
    )
    done = 0
    last_note = 0.0
    while not stop["now"]:
        started = time.monotonic()
        rec.run_once(datetime.now(UTC))
        done += 1
        if started - last_note >= 3600:
            last_note = started
            typer.echo(f"[meme recorder] {_summary(rec.state)}")
        if cycles and done >= cycles:
            break
        rest = settings.cycle_s - (time.monotonic() - started)
        while rest > 0 and not stop["now"]:
            time.sleep(min(rest, 1.0))
            rest -= 1.0
    typer.echo("[meme recorder] stopped")


def _summary(state: dict[str, Any]) -> str:
    c = state.get("counts", {})
    return (
        f"tracking {len(state.get('pools', {}))} pools; seen {c.get('pools_seen', 0)}, "
        f"snapshots {c.get('snapshots', 0)}, safety {c.get('safety', 0)}, "
        f"trade reads {c.get('trades', 0)}, skipped while full {c.get('skipped_full', 0)}"
    )


@app.command("status")
def status() -> None:
    """Show what the recorder has collected so far."""
    path = state_path(data_root())
    if not path.exists():
        typer.echo("meme recorder has not run yet")
        raise typer.Exit(0)
    state = json.loads(path.read_text(encoding="utf-8"))
    typer.echo(_summary(state))
    typer.echo(
        f"last cycle {state.get('last_cycle_utc')}, last good fetch {state.get('last_ok_utc')}"
    )
    failing = {k: v for k, v in state.get("failures", {}).items() if v}
    if failing:
        typer.echo(f"failing in a row: {failing}")


# -- Moonbot, the meme coin paper bot (ADR-069) ----------------------------------------------

moonbot_app = typer.Typer(help="Moonbot: meme coin paper bot, PAPER ONLY (ADR-069).")
app.add_typer(moonbot_app, name="moonbot")

MOONBOT_STATE = ("state", "moonbot.json")
MOONBOT_SUMMARY = ("state", "moonbot-summary.json")
MOONBOT_LOG = ("logs", "moonbot-events.jsonl")
# Moonbot accounts (ADR-075): "" is the $10,000 run, "500" its $500 twin. Each has its own
# settings file, state, summary, journal and archive folder, named moonbot[-<account>].
MOONBOT_ACCOUNTS = ("", "500")
# Stopped for good (ADR-103): its files stay readable, but nothing may run it again.
MOONBOT_RETIRED = frozenset({"500"})
ACCOUNT_OPTION = typer.Option("", "--account", help="Moonbot account: '' (main) or 500 (retired).")


def moonbot_name(account: str) -> str:
    """File stem of a Moonbot account: ``moonbot`` or ``moonbot-<account>``."""
    if account not in MOONBOT_ACCOUNTS:
        raise typer.BadParameter(f"unknown Moonbot account {account!r}; choose '' or 500")
    return f"moonbot-{account}" if account else "moonbot"


def moonbot_files(root: Path, account: str = "") -> tuple[Path, Path, Path]:
    """(state, summary, journal) paths of a Moonbot account under the data root."""
    name = moonbot_name(account)
    return (
        root / "state" / f"{name}.json",
        root / "state" / f"{name}-summary.json",
        root / "logs" / f"{name}-events.jsonl",
    )


def _moonbot_params(config: Path | None, account: str = "") -> Any:
    from trader.meme.params import MoonbotConfigUnresolvedError, load_moonbot_params

    path = config or configs_root() / "meme" / f"{moonbot_name(account)}.yaml"
    try:
        return load_moonbot_params(path)
    except MoonbotConfigUnresolvedError as exc:
        typer.echo(f"[moonbot] not started: {exc} (owner approval needed, ADR-069)")
        raise typer.Exit(EXIT_BLOCKED) from exc
    except (OSError, ValidationError, TypeError) as exc:
        typer.echo(f"[moonbot] settings unusable ({path}): {exc}")
        raise typer.Exit(EXIT_BLOCKED) from exc


def _write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=1), encoding="utf-8")
    tmp.replace(path)


def _archive_moonbot_run(root: Path, state: dict[str, Any], account: str = "") -> Path:
    """Move a finished run's state, summary and journal under ``data/archive/moonbot[-x]/``."""
    stamp = str(state["run_start"])[:19].replace(":", "").replace("-", "")
    dest = root / "archive" / moonbot_name(account) / f"{stamp}-v{state.get('version')}"
    dest.mkdir(parents=True, exist_ok=True)
    state_file, summary_file, log_file = moonbot_files(root, account)
    ledger = root / "state" / f"{moonbot_name(account)}-ai.jsonl"
    # Reason: the state goes last, so a start cut off half way archives the rest next time.
    for src in (summary_file, log_file, ledger, state_file):
        if src.exists():
            shutil.move(str(src), dest / src.name)
    return dest


def _moonbot_advisor(account: str, root: Path, say: Any) -> tuple[Any, int, str]:
    """The AI step for a Moonbot account (ADR-078): advisor or None, grade minutes, status."""
    import os

    from trader.assistant.free_review import KEY_ENV, FreeReviewer
    from trader.assistant.spend import guard_for
    from trader.meme.ai import Advisor, MemeAnswer, account_key
    from trader.perps.review_agents import FreeTradeReviews, load_assistant_settings

    try:
        cfg = load_assistant_settings(configs_root())
    except (OSError, ValueError) as exc:  # Reason: ValidationError and ConfigLoadError too
        return None, 60, f"AI off: assistant settings unusable ({exc})"
    m, key = cfg.meme_ai_decisions, account_key(account)
    mode = m.mode.get(key, "off")
    if mode == "off":
        return None, m.grade_min, "AI off (rules only)"
    models = m.models or cfg.ai_trade_decisions.models
    or_key = os.environ.get(KEY_ENV, "").strip()
    ask: Any = None
    if or_key and models:
        t = cfg.ai_trade_decisions
        client = FreeReviewer(
            or_key,
            FreeTradeReviews(
                enabled=True,
                models=models,
                base_url=t.base_url,
                max_tokens=t.max_tokens,
                reasoning_effort=t.reasoning_effort,
                retries=t.retries,
                timeout_s=t.timeout_s,
            ),
            spend=guard_for(cfg.paid_ai, root),
        )

        def _ask(system: str, payload: dict[str, Any]) -> Any:
            return client.ask(system, payload, models, MemeAnswer)

        ask = _ask

    budget = m.daily_call_budget.get(key, 0)
    advisor = Advisor(
        mode=mode,
        ask=ask,
        ledger_path=root / "state" / f"{moonbot_name(account)}-ai.jsonl",
        budget=budget,
        every_min=m.every_min.get(key, 30),
        entry_veto=m.entry_veto,
        max_age_min=m.max_age_min,
        say=say,
    )
    how = (
        f"up to {budget} requests a day"
        if ask is not None
        else "no key or model: saved answers only"
    )
    return advisor, m.grade_min, f"AI {mode} ({how})"


@moonbot_app.command("run")
def moonbot_run(
    config: Path = typer.Option(None, help="Settings (default configs/meme/moonbot.yaml)."),
    polls: int = typer.Option(0, help="Stop after this many polls (0 = run until stopped)."),
    poll_s: float = typer.Option(15.0, help="Seconds between reads of the recorder's files."),
    account: str = ACCOUNT_OPTION,
) -> None:
    """Run Moonbot on the recorder's live files. Simulated money only."""
    from trader.meme.feed import Tail
    from trader.meme.moonbot import Moonbot

    if account in MOONBOT_RETIRED:
        typer.echo(f"[{moonbot_name(account)}] not started: this account is retired (ADR-103)")
        raise typer.Exit(EXIT_BLOCKED)
    params = _moonbot_params(config, account)
    root = data_root()
    state_file, summary_file, log_file = moonbot_files(root, account)
    tag = f"[{moonbot_name(account)}]"
    state = json.loads(state_file.read_text()) if state_file.exists() else {}
    if "run_start" in state and state.get("version") != params.version:
        # Reason: a run is replayed from its start, so new rules would silently rewrite its
        # past trades. A settings version change archives the old run and starts a new one.
        where = _archive_moonbot_run(root, state, account)
        typer.echo(
            f"{tag} settings v{state.get('version')} -> v{params.version}: "
            f"run since {state['run_start']} archived to {where}; starting a new run"
        )
        state = {}
    if "run_start" not in state:
        started = datetime.now(UTC).isoformat()
        state = {
            "run_start": started,
            "journaled_until": "",
            "version": params.version,
            "one_buy_per_coin_from": started,
        }
        _write_json(state_file, state)
    elif "one_buy_per_coin_from" not in state:
        # Reason: a restart replays the run, so a rule added mid-run must start now (ADR-092);
        # applied from the run's start it would erase past trades and open positions.
        state["one_buy_per_coin_from"] = datetime.now(UTC).isoformat()
        _write_json(state_file, state)
    advisor, grade_min, ai_status = _moonbot_advisor(
        account, root, lambda line: typer.echo(f"{tag} {line}")
    )
    bot = Moonbot(
        params,
        trade_from=state["run_start"],
        advisor=advisor,
        ai_grade_min=grade_min,
        one_buy_per_coin_from=state["one_buy_per_coin_from"],
    )
    tail = Tail(root.joinpath(*EVENTS_DIR))
    stop = {"now": False}

    def _stop(*_: Any) -> None:
        stop["now"] = True

    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)

    exported: dict[str, float] = {}

    def _apply(events: Any) -> None:
        rows = [r for e in events for r in bot.step(e)]
        fresh = [r for r in rows if r["ts"] > state["journaled_until"]]
        if fresh:
            log_file.parent.mkdir(parents=True, exist_ok=True)
            with log_file.open("a", encoding="utf-8") as fh:
                for r in fresh:
                    fh.write(json.dumps(r, separators=(",", ":")) + "\n")
                    if r["type"] in ("OPENED", "CLOSED", "DAY_HALTED") or (
                        r["type"] == "AI_DECISION" and r.get("applied")
                    ):
                        typer.echo(f"{tag} {_line(r)}")
            state["journaled_until"] = max(r["ts"] for r in fresh)
            _write_json(state_file, state)
        _write_json(
            summary_file,
            {
                **bot.summary(),
                "updated_utc": datetime.now(UTC).isoformat(),
                "run_start": state["run_start"],
            },
        )
        if not account:
            # Reason: the main Moonbot's books choose whom the wallet watch follows (ADR-085).
            export_follow_list(bot, root, exported)

    # Reason: the wallet and scam books learn from every recorded day, and the run's own
    # positions are rebuilt by replaying from its start, so no position is ever saved twice.
    _apply(tail.catch_up(None))
    if advisor is not None:
        # Reason: the catch-up replays saved AI answers only; from here on new events may ask.
        advisor.live = True
    typer.echo(
        f"{tag} running (simulated money), run since {state['run_start']}; "
        f"equity ${bot.equity():,.2f}, {len(bot.positions)} open; {ai_status}"
    )
    done = 0
    while not stop["now"]:
        _apply(tail.poll())
        done += 1
        if polls and done >= polls:
            break
        time.sleep(poll_s)
    typer.echo(f"{tag} stopped")


def _line(r: dict[str, Any]) -> str:
    if r["type"] == "OPENED":
        return f"bought {r['token'][:8]} for ${r['usd']:,.2f} at {r['price']:.3g} (simulated)"
    if r["type"] == "CLOSED":
        return f"closed {r['token'][:8]} ({r['reason']}): ${r['pnl_usd']:+,.2f}"
    if r["type"] == "AI_DECISION":
        return f"AI {r['action']} on {r['token'][:8]}: {r.get('reason', '')[:120]}"
    return f"daily loss limit reached; no new buys today (equity ${r['equity_usd']:,.2f})"


@moonbot_app.command("archive")
def moonbot_archive(account: str = ACCOUNT_OPTION) -> None:
    """Copy a retired account's run to data/archive and check the copy (ADR-103)."""
    from trader.meme.archive import ArchiveError, archive_copy

    name = moonbot_name(account)
    if account not in MOONBOT_RETIRED:
        typer.echo(f"{name} is not retired; a settings version change archives its run")
        raise typer.Exit(EXIT_BLOCKED)
    root = data_root()
    try:
        dest, m = archive_copy(
            *moonbot_files(root, account),
            root / "state" / f"{name}-ai.jsonl",
            root / "archive" / name,
            datetime.now(UTC),
        )
    except ArchiveError as exc:
        typer.echo(f"{name} NOT archived: {exc}")
        raise typer.Exit(EXIT_BLOCKED) from exc
    typer.echo(
        f"{name} archived to {dest}: {len(m['files'])} files checked, "
        f"{m['closed_trades']} closed, {m['open_positions']} open, equity ${m['equity_usd']}"
    )


@moonbot_app.command("replay")
def moonbot_replay(
    config: Path = typer.Option(None, help="Settings (default configs/meme/moonbot.yaml)."),
    since: str = typer.Option(None, help="First recorded day to read (YYYY-MM-DD)."),
    trade_from: str = typer.Option(None, help="Learn only before this ISO time, then trade."),
    trades: bool = typer.Option(False, help="Print every closed trade."),
    account: str = ACCOUNT_OPTION,
) -> None:
    """Replay Moonbot on recorded days (research; nothing is saved)."""
    from trader.meme.feed import read_events
    from trader.meme.moonbot import Moonbot

    bot = Moonbot(_moonbot_params(config, account), trade_from=trade_from)
    for e in read_events(data_root().joinpath(*EVENTS_DIR), since):
        for r in bot.step(e):
            if trades and r["type"] == "CLOSED":
                typer.echo(_line(r))
    summary = bot.summary()
    summary["open"] = len(summary["open"])
    typer.echo(json.dumps(summary, indent=1))


@moonbot_app.command("status")
def moonbot_status(account: str = ACCOUNT_OPTION) -> None:
    """Show Moonbot's account (simulated money)."""
    path = moonbot_files(data_root(), account)[1]
    if not path.exists():
        typer.echo("Moonbot has not run yet")
        raise typer.Exit(0)
    s = json.loads(path.read_text(encoding="utf-8"))
    typer.echo(
        f"equity ${s['equity_usd']:,.2f} (simulated), {len(s['open'])} open, "
        f"{s['closed_trades']} closed, net ${s['net_pnl_usd']:+,.2f}; "
        f"{s['smart_wallets']} smart wallets, {s['scam_wallets']} scam wallets"
    )


# Wallet watch and wallet-follow lane (ADR-085); imported last so they can use this module.
from .meme_follow import export_follow_list, follow_app, watch  # noqa: E402

app.add_typer(follow_app, name="follow")
app.command("watch")(watch)
