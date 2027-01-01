"""``trader meme watch`` and ``trader meme follow run|status`` (ADR-085). PAPER ONLY.

``watch`` records followed wallets' trades from the public Solana feed (read-only, no keys).
``follow run`` is the wallet-follow lane on those files: simulated money only.
"""

from __future__ import annotations

import asyncio
import json
import shutil
import signal
import time
from collections.abc import Callable
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from typing import Any

import typer
import yaml
from pydantic import ValidationError

from trader.common.paths import configs_root, data_root

from .common import EXIT_BLOCKED

follow_app = typer.Typer(help="Wallet-follow lane: copy proven meme wallets, PAPER ONLY (ADR-085).")

WATCH_DIR = ("meme", "watch")
FOLLOW_LIST = ("state", "meme-follow-wallets.json")
BANNED = ("state", "meme-follow-banned.json")
MUTED = ("state", "meme-watch-muted.json")
HOLD_STUDY = ("logs", "follow-hold-study.jsonl")
EXPORT_EVERY_S = 300.0


def _files(root: Path) -> tuple[Path, Path, Path]:
    """(state, summary, journal) of the lane."""
    return (
        root / "state" / "follow.json",
        root / "state" / "follow-summary.json",
        root / "logs" / "follow-events.jsonl",
    )


def _write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=1), encoding="utf-8")
    tmp.replace(path)


def _archive_run(root: Path, state: dict[str, Any]) -> Path:
    """Move a finished run's state, summary, journal and dropped wallets under data/archive."""
    stamp = str(state["run_start"])[:19].replace(":", "").replace("-", "")
    dest = root / "archive" / "follow" / f"{stamp}-v{state.get('version')}"
    dest.mkdir(parents=True, exist_ok=True)
    for src in (*_files(root), root.joinpath(*BANNED), root.joinpath(*HOLD_STUDY)):
        if src.exists():
            shutil.move(str(src), dest / src.name)
    return dest


def export_follow_list(bot: Any, root: Path, last: dict[str, float]) -> None:
    """
    Write Moonbot's follow candidates for the wallet watch, at most every 5 minutes.

    Args:
        bot (Any): The main Moonbot engine (its wallet and scam books).
        root (Path): Data root.
        last (dict[str, float]): Holds the last export time between calls.
    """
    from trader.meme.follow import follow_candidates, read_banned

    now = time.monotonic()
    if now - last.get("t", -EXPORT_EVERY_S) < EXPORT_EVERY_S:
        return
    last["t"] = now
    try:
        raw = yaml.safe_load((configs_root() / "meme" / "follow.yaml").read_text())
        from trader.meme.follow import FollowFilters

        f = FollowFilters.model_validate(raw["filters"])
    except (OSError, ValueError, KeyError, TypeError):
        return  # Reason: no lane settings, no list; Moonbot itself must keep running
    today = datetime.now(UTC).date().isoformat()
    # Reason: wallets the lane dropped (losing follows) and the watch muted (bots) stay off.
    skip = read_banned(root.joinpath(*BANNED)) | read_banned(root.joinpath(*MUTED))
    wallets = follow_candidates(bot.wallets, bot.scams, f, today, skip)
    _write_json(
        root.joinpath(*FOLLOW_LIST),
        {"updated_utc": datetime.now(UTC).isoformat(), "wallets": wallets},
    )


def watch(
    config: Path = typer.Option(None, help="Settings (default configs/meme/watch.yaml)."),
) -> None:
    """Record followed wallets' trades as they land (public Solana feed). Read-only."""
    from trader.meme.recorder import EventLog
    from trader.meme.sources import RateLimiter, Sources
    from trader.meme.walletwatch import load_watch_settings
    from trader.meme.watch_loop import WatchLoop

    path = config or configs_root() / "meme" / "watch.yaml"
    try:
        settings = load_watch_settings(path)
    except (OSError, ValidationError, TypeError) as exc:
        typer.echo(f"wallet watch settings unusable ({path}): {exc}")
        raise typer.Exit(EXIT_BLOCKED) from exc
    root = data_root()
    loop = WatchLoop(
        settings,
        root.joinpath(*FOLLOW_LIST),
        root / "state" / "meme-watch.json",
        EventLog(root.joinpath(*WATCH_DIR)),
        Sources(RateLimiter({"dex": 0.3, "rug": 2.0})),
        lambda line: typer.echo(f"[wallet watch] {line}"),
    )

    async def _main() -> None:
        aloop = asyncio.get_running_loop()
        for sig in (signal.SIGTERM, signal.SIGINT):
            aloop.add_signal_handler(sig, loop.stop.set)
        await loop.run()

    typer.echo("[wallet watch] started: read-only, no keys, cannot trade")
    asyncio.run(_main())
    typer.echo("[wallet watch] stopped")


def _params(config: Path | None) -> Any:
    from trader.meme.follow import FollowConfigUnresolvedError, load_follow_params

    path = config or configs_root() / "meme" / "follow.yaml"
    try:
        return load_follow_params(path)
    except FollowConfigUnresolvedError as exc:
        typer.echo(f"follow lane refuses to run, a value is not approved ({path}): {exc}")
        raise typer.Exit(EXIT_BLOCKED) from exc
    except (OSError, ValidationError, ValueError, KeyError, TypeError) as exc:
        typer.echo(f"follow lane settings unusable ({path}): {exc}")
        raise typer.Exit(EXIT_BLOCKED) from exc


@follow_app.command("run")
def follow_run(
    config: Path = typer.Option(None, help="Settings (default configs/meme/follow.yaml)."),
    polls: int = typer.Option(0, help="Stop after this many polls (0 = run until stopped)."),
    poll_s: float = typer.Option(5.0, help="Seconds between reads of the watch files."),
) -> None:
    """Run the wallet-follow lane on the watch's live files. Simulated money only."""
    from trader.meme.feed import Tail
    from trader.meme.follow import FollowLane, write_banned
    from trader.meme.follow_hold import HoldStudy
    from trader.meme.walletwatch import load_watch_settings

    params = _params(config)
    root = data_root()
    state_file, summary_file, log_file = _files(root)
    state = json.loads(state_file.read_text()) if state_file.exists() else {}
    if "run_start" in state and state.get("version") != params.version:
        # Reason: the run is replayed from its start, so new settings would rewrite its past
        # trades. A settings version change archives the old run first (owner rule: always
        # archive a paper run before a reset) and starts a new one, as Moonbot does.
        where = _archive_run(root, state)
        typer.echo(
            f"[follow] settings v{state.get('version')} -> v{params.version}: "
            f"run since {state['run_start']} archived to {where}; starting a new run"
        )
        state = {}
    if "run_start" not in state:
        started = datetime.now(UTC).isoformat()
        state = {
            "run_start": started,
            "journaled_until": "",
            "version": params.version,
            "min_liquidity_from": started,
            "unpriced_from": started,
            "adaptive_hold_from": started,
            "jump_pool_from": started,
        }
        _write_json(state_file, state)
    rules = ("min_liquidity_from", "unpriced_from", "adaptive_hold_from", "jump_pool_from")
    for rule in rules:
        if rule not in state:
            # Reason: a restart replays the run, so a rule added mid-run must start now (ADR-093,
            # ADR-098, ADR-100, ADR-111); applied from the run's start it would rewrite past trades.
            state[rule] = datetime.now(UTC).isoformat()
            _write_json(state_file, state)
    lane = FollowLane(
        params,
        trade_from=state["run_start"],
        min_liquidity_from=state["min_liquidity_from"],
        unpriced_from=state["unpriced_from"],
        adaptive_hold_from=state["adaptive_hold_from"],
        jump_pool_from=state["jump_pool_from"],
    )
    study: HoldStudy | None = None
    try:
        watch = load_watch_settings(configs_root() / "meme" / "watch.yaml")
        study = HoldStudy(lane, watch.price_for_min)
        # Reason: the start replays the whole run, so the study's file is written anew each time.
        root.joinpath(*HOLD_STUDY).unlink(missing_ok=True)
    except Exception as exc:  # noqa: BLE001 (the study only measures; the lane must run)
        typer.echo(f"[follow] hold study off: {type(exc).__name__}: {exc}")
        study = None
    tail = Tail(root.joinpath(*WATCH_DIR))
    stop = {"now": False}

    def _stop(*_: Any) -> None:
        stop["now"] = True

    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)

    def _study(use: Callable[[HoldStudy], Any]) -> Any:
        """Use the study if it is on. A fault in it turns it off and never stops the lane."""
        nonlocal study
        if study is None:
            return None
        try:
            return use(study)
        except Exception as exc:  # noqa: BLE001
            typer.echo(f"[follow] hold study stopped: {type(exc).__name__}: {exc}")
            study = None
            return None

    def _apply(events: Any) -> None:
        rows: list[dict[str, Any]] = []
        studied = len(study.rows) if study else 0
        for e in events:
            done_now = lane.step(e)
            rows += done_now
            _study(partial(_feed_study, e, done_now))
        _study(lambda s: _append(root.joinpath(*HOLD_STUDY), s.rows[studied:]))
        fresh = [r for r in rows if r["ts"] > state["journaled_until"]]
        if fresh:
            log_file.parent.mkdir(parents=True, exist_ok=True)
            with log_file.open("a", encoding="utf-8") as fh:
                for r in fresh:
                    fh.write(json.dumps(r, separators=(",", ":")) + "\n")
                    if r["type"] in ("OPENED", "CLOSED"):
                        typer.echo(f"[follow] {_line(r)}")
            state["journaled_until"] = max(r["ts"] for r in fresh)
            _write_json(state_file, state)
        write_banned(root.joinpath(*BANNED), lane)
        _write_json(
            summary_file,
            {
                **lane.summary(),
                "hold_study": _study(lambda s: s.summary()),
                "updated_utc": datetime.now(UTC).isoformat(),
                "run_start": state["run_start"],
            },
        )

    _apply(tail.catch_up(state["run_start"][:10]))
    typer.echo(
        f"[follow] running (simulated money), run since {state['run_start']}; "
        f"equity ${lane.equity():,.2f}, {len(lane.positions)} open"
    )
    done = 0
    while not stop["now"]:
        _apply(tail.poll())
        done += 1
        if polls and done >= polls:
            break
        time.sleep(poll_s)
    typer.echo("[follow] stopped")


def _feed_study(e: dict[str, Any], done: list[dict[str, Any]], study: Any) -> None:
    study.on_event(e, done)


def _append(path: Path, rows: list[dict[str, Any]]) -> None:
    if not rows:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        fh.writelines(json.dumps(r, separators=(",", ":")) + "\n" for r in rows)


def _line(r: dict[str, Any]) -> str:
    if r["type"] == "OPENED":
        return f"bought {r['mint'][:8]} for ${r['usd']:,.2f} behind {r['wallet'][:6]} (simulated)"
    return f"sold {r['mint'][:8]}: {r['reason']}, {r['pnl_usd']:+,.2f} USD (simulated)"


@follow_app.command("status")
def follow_status() -> None:
    """Show the lane's last summary."""
    _, summary_file, _ = _files(data_root())
    if not summary_file.exists():
        typer.echo("follow lane has not run yet")
        return
    s = json.loads(summary_file.read_text())
    typer.echo(
        f"follow lane: equity ${s['equity_usd']:,.2f}, {len(s['open'])} open, "
        f"{s['closed_trades']} closed, net {s['net_pnl_usd']:+,.2f} USD (simulated)"
    )
