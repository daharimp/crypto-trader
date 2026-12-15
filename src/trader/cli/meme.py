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


def _moonbot_params(config: Path | None) -> Any:
    from trader.meme.params import MoonbotConfigUnresolvedError, load_moonbot_params

    path = config or configs_root() / "meme" / "moonbot.yaml"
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


def _archive_moonbot_run(root: Path, state: dict[str, Any]) -> Path:
    """Move a finished run's state, summary and journal under ``data/archive/moonbot/``."""
    stamp = str(state["run_start"])[:19].replace(":", "").replace("-", "")
    dest = root / "archive" / "moonbot" / f"{stamp}-v{state.get('version')}"
    dest.mkdir(parents=True, exist_ok=True)
    for parts in (MOONBOT_SUMMARY, MOONBOT_LOG, MOONBOT_STATE):
        src = root.joinpath(*parts)
        if src.exists():
            shutil.move(str(src), dest / src.name)
    return dest


@moonbot_app.command("run")
def moonbot_run(
    config: Path = typer.Option(None, help="Settings (default configs/meme/moonbot.yaml)."),
    polls: int = typer.Option(0, help="Stop after this many polls (0 = run until stopped)."),
    poll_s: float = typer.Option(15.0, help="Seconds between reads of the recorder's files."),
) -> None:
    """Run Moonbot on the recorder's live files. Simulated money only."""
    from trader.meme.feed import Tail
    from trader.meme.moonbot import Moonbot

    params = _moonbot_params(config)
    root = data_root()
    state_file, log_file = root.joinpath(*MOONBOT_STATE), root.joinpath(*MOONBOT_LOG)
    state = json.loads(state_file.read_text()) if state_file.exists() else {}
    if "run_start" in state and state.get("version") != params.version:
        # Reason: a run is replayed from its start, so new rules would silently rewrite its
        # past trades. A settings version change archives the old run and starts a new one.
        where = _archive_moonbot_run(root, state)
        typer.echo(
            f"[moonbot] settings v{state.get('version')} -> v{params.version}: "
            f"run since {state['run_start']} archived to {where}; starting a new run"
        )
        state = {}
    if "run_start" not in state:
        state = {
            "run_start": datetime.now(UTC).isoformat(),
            "journaled_until": "",
            "version": params.version,
        }
        _write_json(state_file, state)
    bot = Moonbot(params, trade_from=state["run_start"])
    tail = Tail(root.joinpath(*EVENTS_DIR))
    stop = {"now": False}

    def _stop(*_: Any) -> None:
        stop["now"] = True

    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)

    def _apply(events: Any) -> None:
        rows = [r for e in events for r in bot.step(e)]
        fresh = [r for r in rows if r["ts"] > state["journaled_until"]]
        if fresh:
            log_file.parent.mkdir(parents=True, exist_ok=True)
            with log_file.open("a", encoding="utf-8") as fh:
                for r in fresh:
                    fh.write(json.dumps(r, separators=(",", ":")) + "\n")
                    if r["type"] in ("OPENED", "CLOSED", "DAY_HALTED"):
                        typer.echo(f"[moonbot] {_line(r)}")
            state["journaled_until"] = max(r["ts"] for r in fresh)
            _write_json(state_file, state)
        _write_json(
            root.joinpath(*MOONBOT_SUMMARY),
            {
                **bot.summary(),
                "updated_utc": datetime.now(UTC).isoformat(),
                "run_start": state["run_start"],
            },
        )

    # Reason: the wallet and scam books learn from every recorded day, and the run's own
    # positions are rebuilt by replaying from its start, so no position is ever saved twice.
    _apply(tail.catch_up(None))
    typer.echo(
        f"[moonbot] running (simulated money), run since {state['run_start']}; "
        f"equity ${bot.equity():,.2f}, {len(bot.positions)} open"
    )
    done = 0
    while not stop["now"]:
        _apply(tail.poll())
        done += 1
        if polls and done >= polls:
            break
        time.sleep(poll_s)
    typer.echo("[moonbot] stopped")


def _line(r: dict[str, Any]) -> str:
    if r["type"] == "OPENED":
        return f"bought {r['token'][:8]} for ${r['usd']:,.2f} at {r['price']:.3g} (simulated)"
    if r["type"] == "CLOSED":
        return f"closed {r['token'][:8]} ({r['reason']}): ${r['pnl_usd']:+,.2f}"
    return f"daily loss limit reached; no new buys today (equity ${r['equity_usd']:,.2f})"


@moonbot_app.command("replay")
def moonbot_replay(
    config: Path = typer.Option(None, help="Settings (default configs/meme/moonbot.yaml)."),
    since: str = typer.Option(None, help="First recorded day to read (YYYY-MM-DD)."),
    trade_from: str = typer.Option(None, help="Learn only before this ISO time, then trade."),
    trades: bool = typer.Option(False, help="Print every closed trade."),
) -> None:
    """Replay Moonbot on recorded days (research; nothing is saved)."""
    from trader.meme.feed import read_events
    from trader.meme.moonbot import Moonbot

    bot = Moonbot(_moonbot_params(config), trade_from=trade_from)
    for e in read_events(data_root().joinpath(*EVENTS_DIR), since):
        for r in bot.step(e):
            if trades and r["type"] == "CLOSED":
                typer.echo(_line(r))
    summary = bot.summary()
    summary["open"] = len(summary["open"])
    typer.echo(json.dumps(summary, indent=1))


@moonbot_app.command("status")
def moonbot_status() -> None:
    """Show Moonbot's account (simulated money)."""
    path = data_root().joinpath(*MOONBOT_SUMMARY)
    if not path.exists():
        typer.echo("Moonbot has not run yet")
        raise typer.Exit(0)
    s = json.loads(path.read_text(encoding="utf-8"))
    typer.echo(
        f"equity ${s['equity_usd']:,.2f} (simulated), {len(s['open'])} open, "
        f"{s['closed_trades']} closed, net ${s['net_pnl_usd']:+,.2f}; "
        f"{s['smart_wallets']} smart wallets, {s['scam_wallets']} scam wallets"
    )
