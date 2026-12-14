"""``trader meme record|status``: the meme coin data recorder (ADR-066). Records, never trades."""

from __future__ import annotations

import json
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
