"""``trader ui serve``: read-only phone dashboard (ADR-026).

``trader ui approvals``: the one-tap trade approval page (ADR-088, paper only).
"""

from __future__ import annotations

import os
from typing import Any

import typer

from trader.cli.meme import moonbot_files, moonbot_name
from trader.common.paths import configs_root, data_root
from trader.perps.history import read_events, with_history
from trader.perps.params import (
    PerpsConfigUnresolvedError,
    load_perps_file,
    load_perps_params,
    settings_summary,
)
from trader.perps.prices import fetch_prices
from trader.perps.session import read_status
from trader.profiles.loader import ConfigLoadError, load_yaml
from trader.risk.controls import PersistedKillSwitch
from trader.ui.data import (
    kraken_has,
    kraken_public_ohlc,
    position_stops,
    read_equity_bars,
    status_snapshot,
)
from trader.ui.meme import MemeFeed
from trader.ui.moonbot import moonbot_payload, starting_balance
from trader.ui.server import Sources, serve
from trader.ui.trade_view import trade_payload

app = typer.Typer(help="Read-only dashboard (ADR-026).", no_args_is_help=True)


def _kill_switch() -> dict[str, Any] | None:
    s = PersistedKillSwitch().state()
    if s is None:
        return None
    return {k: str(v) for k, v in s.model_dump(mode="json").items()}


def _live_gate() -> dict[str, Any] | None:
    """Owner-approved live requirements for display, or None if unreadable or unapproved."""
    try:
        raw = load_yaml(configs_root() / "live" / "authorization.yaml")
    except ConfigLoadError:
        return None
    out: dict[str, Any] = {}
    for key, name in (
        ("min_paper_cycles_before_live", "min_paper_cycles"),
        ("max_capital_usd", "max_capital_usd"),
    ):
        param = raw.get(key)
        # Reason: show only owner-approved numbers; TBD or hypothesis values are not displayed.
        if isinstance(param, dict) and param.get("status") == "approved":
            out[name] = param.get("value")
    out["acknowledged"] = raw.get("acknowledgement") is not None
    return out


def _paper_account(account: str) -> dict[str, Any] | None:
    """One paper perps account's summary with its trade history and settings (ADR-038)."""
    from trader.cli.perps import ACCOUNTS, account_equity_path, account_paths

    state, events = account_paths(data_root(), account)
    out = with_history(read_status(state), events)
    if out is None:
        return None
    # Reason: the per-bar equity log (ADR-041) draws the value chart bar by bar (ADR-067).
    stops = position_stops(state)
    out = {
        **out,
        "equity_bars": read_equity_bars(account_equity_path(data_root(), account)),
        "positions": [{**p, **stops.get(p.get("market"), {})} for p in out.get("positions", [])],
    }
    try:
        p = load_perps_params(file_name=ACCOUNTS[account][0])
    except (ValueError, PerpsConfigUnresolvedError) as exc:
        return {**out, "settings_error": f"{type(exc).__name__}: {exc}"}
    # Reason: the config's AI setting can differ from what the run does now (ADR-106).
    settings = {**settings_summary(p), "ai_mode": out.get("ai_mode")}
    return {**out, "account": account, "settings": settings}


def _trade(src: Sources, account: str, coin: str, opened: str) -> dict[str, Any] | None:
    """One trade with its candles and AI calls, for the trade chart (ADR-079)."""
    from trader.cli.perps import ACCOUNTS, account_paths

    symbol = f"{coin}/USD"
    if account not in ACCOUNTS or not kraken_has(symbol):
        return None
    state, events = account_paths(data_root(), account)
    try:
        ladder = settings_summary(load_perps_params(file_name=ACCOUNTS[account][0]))["take_profits"]
    except (ValueError, PerpsConfigUnresolvedError):
        ladder = None
    return trade_payload(
        read_events(events),
        coin,
        opened,
        lambda tf: src.rows(symbol, tf),
        ladder,
        stop_now=position_stops(state).get(coin, {}).get("stop_price"),
    )


def _live_logs() -> dict[str, Any]:
    """Event logs the live stream watches (ADR-079), by the account name the page uses."""
    from trader.cli.perps import ACCOUNTS, RETIRED, account_paths

    return {a: account_paths(data_root(), a)[1] for a in ACCOUNTS if a not in RETIRED}


def _top10_markets() -> list[str]:
    """The ten-coin account's markets from its config, or none if it cannot be read."""
    try:
        return [m.market for m in load_perps_file(file_name="top10.yaml").markets]
    except (ValueError, OSError, ConfigLoadError, PerpsConfigUnresolvedError):
        return []


@app.command("serve")
def serve_cmd(
    host: str = typer.Option(
        "127.0.0.1", "--host", help="Bind address; keep localhost unless behind a private network"
    ),
    port: int = typer.Option(8787, "--port"),
) -> None:
    """Serve the dashboard. GET only; it cannot trade or change settings."""

    def prices() -> dict[str, Any]:
        markets = load_perps_file().price_mints()
        return {k: float(v) for k, v in fetch_prices(markets).items()}

    feed = MemeFeed(data_root() / "state" / "meme-recorder.json", data_root() / "meme" / "recorder")

    def _moonbot(account: str = "") -> dict[str, Any] | None:
        # Reason: Moonbot's own files (ADR-069); coin names and prices from the recorder's.
        names, prices = feed.lookup()
        state, summary, journal = moonbot_files(data_root(), account)
        return moonbot_payload(
            summary,
            journal,
            starting_balance(configs_root() / "meme" / f"{moonbot_name(account)}.yaml"),
            names=lambda pool: names.get(pool, ""),
            price=lambda pool: prices.get(pool),
            state_path=state,
        )

    # ADR-075: the $500 twins, each read from its own files like the account it copies.
    twins: dict[str, Any] = {
        name: (lambda n=name: _paper_account(n))
        for name in ("main-500", "degen-500", "spot-perps-500")
    }
    twins["moonbot-500"] = lambda: _moonbot("500")

    src = Sources(
        lambda: status_snapshot(data_root(), _kill_switch(), _live_gate()),
        kraken_public_ohlc,
        load_perps_params,
        prices,
        # Reason: the same state files and event logs `trader perps paper run --account`
        # writes (cli/perps.py); read only.
        lambda: _paper_account("main"),
        lambda: _paper_account("degen"),
        lambda: _paper_account("top10"),
        _top10_markets,
        perps_spot_perps=lambda: _paper_account("spot-perps"),
        # Reason: the recorder's own files (ADR-066), read only (ADR-067).
        meme=feed.payload,
        moonbot=_moonbot,
        twins=twins,
        trade_accounts=frozenset(
            {"main", "degen", "spot-perps", "main-500", "degen-500", "spot-perps-500"}
        ),
        live_logs=_live_logs(),
    )
    src.trade = lambda a, c, o: _trade(src, a, c, o)
    # Reason: in Docker the server binds 0.0.0.0 inside the container, while compose
    # publishes it on the host's 127.0.0.1 only (docker-compose.yml, ADR-026).
    in_container = os.environ.get("TRADER_IN_CONTAINER") == "1"
    if host not in ("127.0.0.1", "localhost", "::1") and not in_container:
        typer.echo(
            "warning: serving beyond this machine; put it behind a VPN or SSH tunnel", err=True
        )
    httpd = serve(src, host, port)
    typer.echo(f"dashboard: http://{host}:{httpd.server_address[1]}/  (Ctrl-C to stop)")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass


def _start_telegram(root: Any) -> None:
    """Read Take/Skip presses from the Telegram bot in a thread, when it is set up (ADR-088)."""
    import threading

    from trader.session.telegram import CHAT_ENV, TelegramClient, poll_answers

    client = TelegramClient.from_env()
    if client is None:
        typer.echo("telegram: off (no bot token in the environment)")
        return
    if client.chat_id is None:
        typer.echo(f"telegram: send /start to the bot to get your chat id, then set {CHAT_ENV}")
    threading.Thread(target=poll_answers, args=(client, root), daemon=True).start()
    typer.echo("telegram: reading button presses")


@app.command("approvals")
def approvals_cmd(
    host: str = typer.Option(
        "127.0.0.1", "--host", help="Bind address; keep localhost unless behind a private network"
    ),
    port: int = typer.Option(8788, "--port"),
) -> None:
    """Serve the one-tap trade approval page (ADR-088, paper only).

    It writes only taps, the approval settings and the AI mode (`/ai`) under data/approvals.
    """
    from trader.ui.approvals_server import serve as serve_approvals

    in_container = os.environ.get("TRADER_IN_CONTAINER") == "1"
    if host not in ("127.0.0.1", "localhost", "::1") and not in_container:
        typer.echo(
            "warning: serving beyond this machine; put it behind a VPN or SSH tunnel", err=True
        )
    root = data_root() / "approvals"
    httpd = serve_approvals(root, host, port)
    typer.echo(f"approvals: http://{host}:{httpd.server_address[1]}/  (Ctrl-C to stop)")
    _start_telegram(root)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
