"""``trader perps validate|prices|backtest|paper``: Jupiter Perps, paper only (ADR-025)."""

from __future__ import annotations

import dataclasses
import json
import signal
import threading
import time
from collections.abc import Callable
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import typer

from trader.common.paths import configs_root, data_root
from trader.data.frames import columns
from trader.data.store import DatasetStore
from trader.perps import ai_mode
from trader.perps.backtest import Bar, run_perps_backtest
from trader.perps.params import (
    PerpsConfigUnresolvedError,
    PerpsParams,
    load_perps_file,
    load_perps_params,
)
from trader.perps.prices import PriceUnavailableError, fetch_prices
from trader.perps.signals import DEFAULT_SIGNAL

from .common import EXIT_BLOCKED, EXIT_INVALID

app = typer.Typer(help="Jupiter Perps research, paper only (ADR-025).", no_args_is_help=True)

# Separate paper accounts (ADR-038): name -> (config file under configs/perps/, file stem
# for data/state/<stem>.json and data/logs/<stem>-events.jsonl, alert prefix).
ACCOUNTS = {
    "main": ("jupiter.yaml", "perps-paper", "[perps paper]"),
    "degen": ("jupiter-degen.yaml", "perps-degen", "[perps degen]"),
    "spot-perps": ("jupiter-spot-perps.yaml", "perps-spot-perps", "[spot perps]"),
    "top10": ("top10.yaml", "perps-top10", "[perps top10]"),
    # $500 small-account twins (ADR-075, UD-43): same rules at $500 on the US venue's coins.
    "main-500": ("main-500.yaml", "perps-main-500", "[main $500]"),
    "degen-500": ("degen-500.yaml", "perps-degen-500", "[degen $500]"),
    "spot-perps-500": ("spot-perps-500.yaml", "perps-spot-perps-500", "[spot perps $500]"),
    # ADR-087: rules-only copies that full AI authority on main and degen is graded against.
    # Same config file, with the AI step taken out at load (RULES_ONLY), so they never drift.
    "main-rules": ("jupiter.yaml", "perps-main-rules", "[main rules-only]"),
    "degen-rules": ("jupiter-degen.yaml", "perps-degen-rules", "[degen rules-only]"),
    # ADR-088: main's config, every new entry waits for the owner's one-tap approval.
    "main-hybrid": ("jupiter.yaml", "perps-main-hybrid", "[main hybrid]"),
    # ADR-089: rules-only copies of the other AI-run accounts. Each runs inside its account's
    # own container (COMPANIONS), so the server needs no extra service or memory for it.
    "spot-perps-rules": ("jupiter-spot-perps.yaml", "perps-spot-perps-rules", "[spot rules]"),
    "main-500-rules": ("main-500.yaml", "perps-main-500-rules", "[main $500 rules]"),
    "degen-500-rules": ("degen-500.yaml", "perps-degen-500-rules", "[degen $500 rules]"),
    "spot-perps-500-rules": (
        "spot-perps-500.yaml",
        "perps-spot-perps-500-rules",
        "[spot $500 rules]",
    ),
}
COMPANIONS = {
    "spot-perps": "spot-perps-rules",
    "main-500": "main-500-rules",
    "degen-500": "degen-500-rules",
    "spot-perps-500": "spot-perps-500-rules",
}
RULES_ONLY = frozenset({"main-rules", "degen-rules", *COMPANIONS.values()})
# Reason: a retired account keeps its entry so its archived runs stay listable, but nothing
# runs it any more, so the watchdog must not report its missing state (ADR-063).
RETIRED = frozenset({"top10"})
ACCOUNT_HELP = (
    "Paper account: main (the running one), degen (ADR-038), spot-perps (spot's trend "
    "rule long and short at 1x, ADR-044), top10 (retired, ADR-063: kept for its runs), or a "
    "$500 twin: main-500, degen-500, spot-perps-500 (ADR-075), or a rules-only copy: "
    "main-rules, degen-rules (ADR-087), spot-perps-rules, main-500-rules, degen-500-rules, "
    "spot-perps-500-rules (ADR-089), or main-hybrid (one-tap approval, ADR-088)."
)
# Reason: spot code is long-only by the safety rules, so spot's trend rule runs both ways in
# this paper perps account (ADR-044); it must always run that rule, whatever --signal says.
FIXED_SIGNALS = {
    name: DEFAULT_SIGNAL
    for name in ("spot-perps", "spot-perps-500", "spot-perps-rules", "spot-perps-500-rules")
}
DEFAULT_TIMEFRAME = "4h"
# Reason: the owner chose hourly decisions for the ten-coin account (UD-33); a start on
# another timeframe would begin a different run, so it is refused instead (ADR-051).
FIXED_TIMEFRAMES = {"top10": "1h"}
# Accounts that read many markets: name -> (seconds between candle requests, seconds to wait
# after a bar closes). Twenty requests a cycle are spaced out, and the later start keeps
# them out of the second in which the three-coin accounts ask for the same pairs (ADR-051).
# UD-38: main, degen and spot-perps read the same ten coins, so they are paced too and start
# in turn after each bar (main 90 s, spot-perps 120 s, degen 150 s; top10's slot was 180 s).
PACING: dict[str, tuple[float, int]] = {
    "main": (1.0, 90),
    "spot-perps": (1.0, 120),
    "degen": (1.0, 150),
    "top10": (1.0, 180),
    # ADR-075: the $500 twins ask after the $10k bots, in the same order, 30 s apart.
    "main-500": (1.0, 180),
    "spot-perps-500": (1.0, 210),
    "degen-500": (1.0, 240),
    # ADR-087: the rules-only copies ask last.
    "main-rules": (1.0, 270),
    "degen-rules": (1.0, 300),
    "main-hybrid": (1.0, 330),  # ADR-088
}


def resolve_signal(account: str, requested: str | None) -> str:
    """The signal an account runs (``--signal`` or its default); ValueError if it is fixed."""
    fixed = FIXED_SIGNALS.get(account)
    if fixed is None:
        return requested or DEFAULT_SIGNAL
    if requested not in (None, fixed):
        raise ValueError(f"account {account} only runs {fixed}, not {requested}")
    return fixed


def resolve_timeframe(account: str, requested: str | None) -> str:
    """The timeframe an account decides on (``1h``/``4h``); ValueError if it is fixed."""
    fixed = FIXED_TIMEFRAMES.get(account)
    if fixed is None:
        return requested or DEFAULT_TIMEFRAME
    if requested not in (None, fixed):
        raise ValueError(f"account {account} only runs on {fixed}, not {requested}")
    return fixed


def account_paths(root: Path, account: str) -> tuple[Path, Path]:
    """
    State file and event log of a paper perps account.

    Args:
        root (Path): Data directory.
        account (str): Account name from ``ACCOUNTS``.

    Returns:
        tuple[Path, Path]: ``(state, events)``.
    """
    stem = ACCOUNTS[account][1]
    return root / "state" / f"{stem}.json", root / "logs" / f"{stem}-events.jsonl"


def account_equity_path(root: Path, account: str) -> Path:
    """Per-bar equity log of a paper perps account (ADR-041): ``logs/<stem>-equity.jsonl``."""
    return root / "logs" / f"{ACCOUNTS[account][1]}-equity.jsonl"


def account_archive_dir(root: Path, account: str) -> Path:
    """Folder of an account's archived runs (ADR-041): ``archive/perps/<stem>``."""
    return root / "archive" / "perps" / ACCOUNTS[account][1]


def _account_or_exit(account: str) -> str:
    if account not in ACCOUNTS:
        typer.echo(f"unknown account {account!r}; choose one of {sorted(ACCOUNTS)}", err=True)
        raise typer.Exit(EXIT_INVALID)
    return account


def _ai_for(
    account: str, params: PerpsParams
) -> tuple[object | None, object | None, str, object | None]:
    """
    The AI step's client and settings for ``account`` (ADR-059), a one-line status, and the
    panel's technical analyst (ADR-083) when its mode is not ``off``.
    """
    import os

    from trader.assistant.free_review import KEY_ENV, FreeReviewer
    from trader.assistant.spend import guard_for
    from trader.intel import market as market_intel
    from trader.perps.ai_news import fetch_news
    from trader.perps.ai_panel import make_ask
    from trader.perps.ai_ta import intel_numbers, make_analyst
    from trader.perps.review_agents import FreeTradeReviews, load_assistant_settings

    if not params.ai_decisions:
        return None, None, "AI decisions off (rules only)", None
    settings = load_assistant_settings(configs_root())
    cfg = settings.ai_trade_decisions
    key = os.environ.get(KEY_ENV, "").strip()
    if not key or not cfg.models:
        return (
            None,
            cfg,
            "AI step has no key or model: rules only",
            None,
        )
    client = FreeReviewer(
        key,
        FreeTradeReviews(
            enabled=True,
            models=cfg.models,
            base_url=cfg.base_url,
            max_tokens=cfg.max_tokens,
            reasoning_effort=cfg.reasoning_effort,
            retries=cfg.retries,
            timeout_s=cfg.timeout_s,
        ),
        spend=guard_for(settings.paid_ai, data_root()),
    )
    budget = cfg.daily_call_budget.get(account, 0)

    def raw(system: str, payload: dict[str, Any], models: list[str], schema: Any) -> Any:
        return client.ask(system, payload, models, schema)

    # Reason: one macro view, refreshed every few hours, serves every account (ADR-061); each
    # refresh also saves the advisory market intel (ADR-073) that every model then sees. The
    # snapshot is shared, so it covers every running account's coins, not just this one's.
    root = data_root()
    news, intel = market_intel.panel_sources(root, _traded_coins(params), fetch_news)
    ask = make_ask(raw, cfg.models, cfg.panel, root / "state" / "ai-macro.json", news, intel=intel)
    panel = "4-AI panel" if cfg.panel.enabled else "1 model"
    ta_cfg = cfg.panel.ta_analyst
    analyst = None
    if ta_cfg.mode != "off" and ta_cfg.models:
        analyst = make_analyst(raw, ta_cfg, intel_numbers(root), root / "state")
        panel += f" + TA analyst ({ta_cfg.mode})"
    # Reason: what the AI may do comes from the saved run, not the config (ADR-106).
    status = f"AI step on ({panel}), up to {budget} requests a day"
    return ask, cfg, status, analyst


def _intel_refresher(params: PerpsParams) -> Callable[[], None]:
    """
    The main loop's hourly market-intel refresh (ADR-073 amendment).

    The snapshot no longer waits for an AI request: each service tries once a minute and the
    first one in a new UTC hour takes it. A failure is logged and never stops the session.
    """
    from trader.intel.refresh import refresh_if_stale
    from trader.perps.ai_news import fetch_news

    root = data_root()
    coins = _traded_coins(params)
    warned = {"flag": False}
    running: dict[str, threading.Thread | None] = {"thread": None}

    def work() -> None:
        try:
            refresh_if_stale(root, coins, fetch_news)
            warned["flag"] = False
        except Exception as exc:  # noqa: BLE001 - intel is advisory; trading goes on
            if not warned["flag"]:
                typer.echo(f"market intel refresh failed: {type(exc).__name__}: {exc}", err=True)
            warned["flag"] = True

    def refresh() -> None:
        # Reason: a slow venue can take minutes (about 20 requests at 15s each); a
        # background thread keeps the trading cycle on time, and one at a time is enough.
        thread = running["thread"]
        if thread is not None and thread.is_alive():
            return
        thread = threading.Thread(target=work, name="market-intel", daemon=True)
        running["thread"] = thread
        thread.start()

    return refresh


def _traded_coins(params: PerpsParams) -> list[str]:
    """Every coin a running paper account trades (this account's first), deduplicated."""
    coins = list(params.markets)
    for name, (file_name, _, _) in ACCOUNTS.items():
        if name in RETIRED:
            continue
        try:
            coins += list(load_perps_params(file_name=file_name).markets)
        except Exception:  # noqa: BLE001 - an unloadable account just adds no coins
            continue
    return list(dict.fromkeys(coins))


def _approval_for(account: str, alerter: Any, step: Any) -> tuple[Any, Any]:
    """
    One-tap approval for ``account`` (ADR-088): its gate, and a sender with Take/Skip buttons.

    Off (``(None, None)``) unless ``configs/approvals.yaml`` lists the account. Telegram gets
    Take/Skip buttons whenever the bot is set up; ntfy gets them when ``APPROVALS_BASE_URL``
    (the approval page on the owner's tailnet) is set.
    """
    import os
    from urllib.parse import urlencode

    from trader.perps.approval_gate import Gate
    from trader.perps.approvals import ApprovalStore, Proposal, load_settings
    from trader.session.telegram import tap_data

    try:
        settings = load_settings(configs_root() / "approvals.yaml", account)
    except ValueError as exc:
        typer.echo(f"perps session not started: {exc}", err=True)
        raise typer.Exit(EXIT_INVALID) from None
    if settings is None:
        return None, None
    try:
        gate = Gate(settings, ApprovalStore(data_root() / "approvals", account), step)
    except ValueError as exc:
        typer.echo(f"perps session not started: {exc}", err=True)
        raise typer.Exit(EXIT_INVALID) from None
    base = os.environ.get("APPROVALS_BASE_URL", "").strip().rstrip("/")

    def send(p: Proposal, text: str) -> None:
        def url(action: str) -> str:
            q = {"account": account, "id": p.id, "token": p.token, "action": action}
            return f"{base}/api/answer?{urlencode(q)}"

        # Reason: ntfy buttons call the page on the tailnet; Telegram buttons come back through
        # the bot (the approvals service reads them), so they need no address at all.
        actions = (
            [
                ("http", "Take", url("take")),
                ("http", "Skip", url("skip")),
                ("view", "Details", f"{base}/"),
            ]
            if base
            else None
        )
        buttons = [
            ("Take", tap_data(account, p.id, "take")),
            ("Skip", tap_data(account, p.id, "skip")),
        ]
        alerter.send(text, title=f"Approve {p.side} {p.market}?", actions=actions, buttons=buttons)

    return gate, send


def _params_or_exit(account: str = "main") -> PerpsParams:
    """Load an account's perps parameters or exit 3 (unresolved) / 2 (invalid)."""
    try:
        params = load_perps_params(file_name=ACCOUNTS[_account_or_exit(account)][0])
        if account in RULES_ONLY:
            # Reason: the copy must run the same rules with no AI step at all (ADR-087).
            params = dataclasses.replace(params, ai_decisions=None, ai_authority=None)
        return params
    except PerpsConfigUnresolvedError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(EXIT_BLOCKED) from None
    except ValueError as exc:
        typer.echo(f"invalid perps config: {exc}", err=True)
        raise typer.Exit(EXIT_INVALID) from None


@app.command("validate")
def validate(account: str = typer.Option("main", "--account", help=ACCOUNT_HELP)) -> None:
    """Check an account's perps config. Exit 3 lists every unresolved value."""
    params = _params_or_exit(account)
    stop = params.stop_loss_pct_of_collateral
    tps, rest = params.take_profits, params.cooldown_after_loss_hours
    low, high = params.min_collateral_per_position_pct, params.max_collateral_per_position_pct
    # Reason: with a size range (ADR-054) the line shows both ends and what picks between them.
    share = f"{high}%" if low is None else f"{low}% to {high}% (chosen by confidence)"
    ladder = (
        "off"
        if tps is None
        else "/".join(f"{r}R" for r, _ in tps) + " closing " + "/".join(f"{p}%" for _, p in tps)
    )
    # ADR-079: the optional early locks show only when on.
    if params.take_profit_1_chart_max_r is not None:
        ladder += f" (TP1 at a chart level up to {params.take_profit_1_chart_max_r}R)"
    if params.breakeven_at_r is not None:
        ladder += f", stop to breakeven at {params.breakeven_at_r}R"
    typer.echo(
        f"perps config {ACCOUNTS[account][0]} v{params.version}: all values approved "
        f"(paper only); {share} collateral per position, "
        f"buffer {params.liquidation_buffer_daily_moves or 'off'} daily moves, "
        f"stop {f'{stop}% of collateral' if stop else 'off'}, "
        f"daily loss limit {params.daily_loss_limit_pct}%, take-profit ladder {ladder}, "
        f"cooldown after a losing trade {f'{rest} hours' if rest else 'off'}, "
        f"AI decisions {params.ai_decisions or 'off'}"
        + (", AI authority full" if params.ai_authority == "full" else "")
        # Reason: the running account may differ (pull-back or `/ai`, ADR-106).
        + (" (default; `perps paper status` shows the mode now)" if params.ai_decisions else "")
    )


@app.command("prices")
def prices() -> None:
    """Print current public USD prices from Jupiter (read-only)."""
    try:
        markets = load_perps_file().price_mints()
        for market, price in fetch_prices(markets).items():
            typer.echo(f"{market}: {price}")
    except PriceUnavailableError as exc:
        typer.echo(f"PRICE_UNAVAILABLE: {exc}", err=True)
        raise typer.Exit(EXIT_BLOCKED) from None


@app.command("backtest")
def backtest(
    dataset: list[str] = typer.Option(..., "--dataset", help="MARKET=dataset_id, repeatable"),
    fast: int = typer.Option(20, "--fast"),
    slow: int = typer.Option(50, "--slow"),
    long_only: bool = typer.Option(False, "--long-only"),
) -> None:
    """Replay the sma_stance signal through the paper perps account."""
    params = _params_or_exit()
    store = DatasetStore()
    bars: dict[str, list[Bar]] = {}
    for spec in dataset:
        market, _, ds = spec.partition("=")
        if not ds:
            typer.echo(f"expected MARKET=dataset_id, got {spec}", err=True)
            raise typer.Exit(EXIT_INVALID)
        _, df = store.load(ds)
        bars[market] = [
            Bar(t, o, h, lo, c)
            for t, o, h, lo, c in zip(
                *(columns(df, k) for k in ("open_time_utc", "open", "high", "low", "close")),
                strict=True,
            )
        ]
    r = run_perps_backtest(params, bars, fast, slow, allow_shorts=not long_only)
    typer.echo(
        json.dumps(
            {
                "disclaimer": "Simulated results on historical data. Not a forecast. "
                "Profitability is not guaranteed or implied.",
                "start_equity_usd": str(r.start_equity_usd),
                "end_equity_usd": str(r.end_equity_usd),
                "max_drawdown_pct": str(r.max_drawdown_pct),
                "trades": r.trades,
                "liquidations": r.liquidations,
                "fees_paid_usd": str(r.fees_paid_usd),
                "rejections": r.rejections,
            },
            indent=2,
        )
    )


paper_app = typer.Typer(
    help="Forward paper perps session on live prices: long and short (ADR-031).",
    no_args_is_help=True,
)
app.add_typer(paper_app, name="paper")


@paper_app.command("run")
def paper_run(
    once: bool = typer.Option(False, "--once", help="Process due bars once, then exit."),
    timeframe: str | None = typer.Option(
        None,
        "--timeframe",
        help=(
            "How often to check: 4h (default), or 1h (the trend still comes from 4h "
            "candles). top10 always runs on 1h."
        ),
    ),
    signal_name: str | None = typer.Option(
        None,
        "--signal",
        help=(
            f"Default {DEFAULT_SIGNAL} (50/200 trend, 10/30 in ranges, both ways, ADR-044); "
            "also tsmom_30d, "
            "sma_stance_20_50, consensus_sma_tsmom. spot-perps always runs "
            f"{DEFAULT_SIGNAL}."
        ),
    ),
    account: str = typer.Option("main", "--account", help=ACCOUNT_HELP),
) -> None:
    """Run the paper perps session until stopped. Paper only: it cannot place a real order.

    Exit 3 if any perps value is unapproved; exit 2 if the saved state does not match.
    """
    from trader.perps.candles import PacedFetcher
    from trader.perps.session import (
        SETTLE_SECONDS,
        CandleFetcher,
        PerpsSession,
        SessionStateError,
    )
    from trader.perps.signals import make_signal
    from trader.perps.version_stamp import stamp
    from trader.risk.controls import PersistedKillSwitch
    from trader.session.alerts import Alerter
    from trader.ui.data import kraken_has, kraken_public_ohlc

    params = _params_or_exit(account)
    try:
        signal_name = resolve_signal(account, signal_name)
        timeframe = resolve_timeframe(account, timeframe)
        no_feed = [m for m in params.markets if not kraken_has(f"{m}/USD")]
        if no_feed:
            # Reason: a market without candles could never be marked or stopped, so the
            # account does not start at all (fail closed) instead of failing every cycle.
            raise ValueError(f"no public candle feed is listed for {', '.join(no_feed)}")
    except ValueError as exc:
        typer.echo(f"perps session not started: {exc}", err=True)
        raise typer.Exit(EXIT_INVALID) from None
    alerter = Alerter.from_env(ACCOUNTS[account][2])
    ai_ask, ai_cfg, ai_status, ai_ta = _ai_for(account, params)
    state_path, events_path = account_paths(data_root(), account)
    paced = PACING.get(account)
    fetch: CandleFetcher = (
        PacedFetcher(kraken_public_ohlc, spacing_s=paced[0]) if paced else kraken_public_ohlc
    )
    try:
        session = PerpsSession(
            params,
            fetch,
            state_path,
            events_path,
            notify=alerter.send,
            halted=PersistedKillSwitch().is_engaged,
            # Reason: an hourly sweep reads its 30-day trend from 4h candles (ADR-040).
            signal=make_signal(signal_name, 6),
            signal_name=signal_name,
            timeframe=timeframe,
            trend_timeframe="4h" if timeframe == "1h" else None,
            equity_path=account_equity_path(data_root(), account),
            settle_seconds=paced[1] if paced else SETTLE_SECONDS,
            ai_ask=ai_ask,  # type: ignore[arg-type]
            ai_cfg=ai_cfg,  # type: ignore[arg-type]
            ai_ta=ai_ta,  # type: ignore[arg-type]
            account=account,
            # Reason: without a key or model the account runs on its rules, whatever the config.
            stamp=stamp(ai_cfg if ai_ask else None),  # type: ignore[arg-type]
            # Reason: a rules-only copy is the yardstick; it never reads an AI mode (ADR-106).
            ai_mode_root=None if account in RULES_ONLY else data_root() / "approvals",
            ai_mode_config=None if account in RULES_ONLY else configs_root() / "ai_modes.yaml",
        )
    except (SessionStateError, ValueError) as exc:
        typer.echo(f"perps session not started: {exc}", err=True)
        raise typer.Exit(EXIT_INVALID) from None
    from trader.perps.session import TIMEFRAMES

    session.approval, session.approval_notify = _approval_for(
        account, alerter, TIMEFRAMES[timeframe]
    )
    companions = _companions(account, session, alerter.send)
    session.once = once
    resumed = session.acct is not None
    typer.echo(f"perps paper session {'resumed' if resumed else 'starting'}; state: {state_path}")
    if once:
        events = session.cycle(datetime.now(UTC))
        typer.echo(json.dumps({"events": len(events), **session.meta}, indent=1))
        return
    stop = {"flag": False}

    def _stop(signum: int, frame: object) -> None:
        stop["flag"] = True

    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)
    if (mode := _ai_mode_status(session)) is not None:
        ai_status += f"; {ai_mode.line(mode)}"
    alerter.send(f"session {'resumed' if resumed else 'started'} (simulated money); {ai_status}")
    refresh_intel = _intel_refresher(params)
    failing = tend_failing = False
    while not stop["flag"]:
        now = datetime.now(UTC)
        try:
            session.tend(now)  # ADR-088: taps and expiries between bars
            tend_failing = False
        except SessionStateError:
            pass  # Reason: the cycle below reports an archived run and exits.
        except Exception as exc:  # noqa: BLE001 - approval must never stop the session
            if not tend_failing:  # Reason: alert once per outage, not every minute.
                alerter.send(f"approval check failed: {type(exc).__name__}: {exc}")
            tend_failing = True
        # Reason: the rules-only copy goes first, so the AI guard reads its newest equity.
        companions = _cycle_companions(companions, now, alerter.send)
        if session.due(now):
            try:
                session.cycle(now)
                if failing:
                    alerter.send("price data is back; session continuing")
                failing = False
            except SessionStateError as exc:
                # Reason: the run was archived under this process (ADR-041); exiting lets the
                # container restart into a fresh run instead of resurrecting the old one.
                alerter.send(f"session stopped: {exc}")
                typer.echo(f"perps session stopped: {exc}", err=True)
                raise typer.Exit(EXIT_INVALID) from None
            except Exception as exc:  # noqa: BLE001 - keep the loop alive; retry next tick
                # Reason: alert once per outage, not every minute.
                if not failing:
                    alerter.send(f"cycle failed, will retry: {type(exc).__name__}: {exc}")
                failing = True
        if session.ai_mode_root is not None and (mode := _ai_mode_status(session)) is not None:
            ai_mode.publish(session.ai_mode_root, mode)  # ADR-106: what /ai shows
        refresh_intel()
        time.sleep(60)
    typer.echo("perps paper session stopped")


def _ai_mode_status(session: Any) -> dict[str, Any] | None:
    """The account's true AI mode now (ADR-106); None for one that has no AI mode."""
    if session.account not in ai_mode.ACCOUNTS or session.params.ai_decisions is None:
        return None
    asked = ai_mode.pending(
        session.meta, session.account, session.ai_mode_root, session.ai_mode_config
    )
    return ai_mode.status(
        session.params,
        session.meta,
        session.account,
        session.state_path.parent,
        session.ai_ask is not None,
        None if asked is None else asked["mode"],
    )


def _companions(account: str, host: Any, say: Callable[..., Any]) -> list[Any]:
    """
    The rules-only copy that runs inside ``account``'s process (ADR-089), if it has one.

    It reads the same candles on the same timeframe and signal as its host, with the AI step
    taken out, and sends no alerts of its own. A copy that cannot start is reported once and
    left out; the host account runs either way.
    """
    from trader.perps.candles import PacedFetcher
    from trader.perps.session import PerpsSession, SessionStateError
    from trader.perps.signals import make_signal
    from trader.perps.version_stamp import stamp

    name = COMPANIONS.get(account)
    if name is None:
        return []
    # Reason: the copy doubles this process's candle requests, so an unpaced host's copy
    # spaces its own out (the paced hosts' fetcher already does).
    fetch = host.fetch if isinstance(host.fetch, PacedFetcher) else PacedFetcher(host.fetch, 1.0)
    try:
        params = _params_or_exit(name)
        state_path, events_path = account_paths(data_root(), name)
        copy = PerpsSession(
            params,
            fetch,
            state_path,
            events_path,
            notify=lambda _line: None,
            halted=host.halted,
            signal=make_signal(host.signal_name, 6),
            signal_name=host.signal_name,
            timeframe=host.timeframe,
            trend_timeframe=host.trend_timeframe,
            equity_path=account_equity_path(data_root(), name),
            settle_seconds=host.settle_seconds,
            account=name,
            stamp=stamp(None),
        )
    except typer.Exit as exc:
        say(f"rules-only copy {name} not started: its settings did not load (exit {exc.exit_code})")
        return []
    except (SessionStateError, ValueError) as exc:
        say(f"rules-only copy {name} not started: {exc}")
        return []
    return [copy]


def _cycle_companions(copies: list[Any], now: datetime, say: Callable[..., Any]) -> list[Any]:
    """Cycle each due copy; a copy whose run was archived is dropped, any error reported."""
    from trader.perps.session import SessionStateError

    kept: list[Any] = []
    for c in copies:
        if not c.due(now):
            kept.append(c)
            continue
        try:
            c.cycle(now)
            c.failing = False
            kept.append(c)
        except SessionStateError as exc:
            say(f"rules-only copy {c.account} stopped: {exc}")
        except Exception as exc:  # noqa: BLE001 - a copy must never stop its host account
            if not getattr(c, "failing", False):
                say(f"rules-only copy {c.account} cycle failed: {type(exc).__name__}: {exc}")
            c.failing = True
            kept.append(c)
    return kept


@paper_app.command("status")
def paper_status(account: str = typer.Option("main", "--account", help=ACCOUNT_HELP)) -> None:
    """Show a paper perps session: equity, positions, and progress."""
    from trader.perps.session import read_status

    s = read_status(account_paths(data_root(), _account_or_exit(account))[0])
    # Reason: the main account's wording is unchanged; only other accounts are named.
    label = "" if account == "main" else f" {account}"
    if s is None:
        typer.echo(f"no perps paper{label} session has run on this machine yet")
        return
    start, equity = Decimal(s["start_equity_usd"]), Decimal(s["equity_usd"])
    typer.echo(
        f"perps paper{label} ({s['signal']}, {s['timeframe']}): equity ${equity:.2f} "
        f"({equity - start:+.2f} from ${start:.2f}), largest drop {s['max_drawdown_pct']}%, "
        f"fees ${Decimal(s['fees_paid_usd']):.2f}, {s['cycles']} bars processed, "
        f"last bar {s['last_bar']}"
    )
    if s["ai_mode"] != "off":
        typer.echo(f"  AI mode: {s['ai_mode']}")
    for p in s["positions"]:
        typer.echo(
            f"  {p['side']} {p['market']}: ${p['size_usd']} position on "
            f"${p['collateral_usd']} collateral, entry {p['entry_price']}"
        )
    if not s["positions"]:
        typer.echo("  no open positions")
    typer.echo("Simulated money. Results are not a forecast; profit is not guaranteed.")


def _money(x: object) -> str:
    return "?" if x is None else f"${Decimal(str(x)):,.2f}"


@paper_app.command("reset")
def paper_reset(
    reason: str = typer.Option(..., "--reason", help="Why this run ends (kept in its summary)."),
    account: str = typer.Option("main", "--account", help=ACCOUNT_HELP),
) -> None:
    """Archive the current run and start the next one fresh. Nothing is deleted (ADR-041).

    Stop the account first (`docker compose stop perps`), then start it again afterwards.
    Exit 2 if there is no saved run or the archive folder already exists.
    """
    from trader.perps.runs import RunArchiveError, archive_run

    root = data_root()
    state_path, events_path = account_paths(root, _account_or_exit(account))
    try:
        run_dir = archive_run(
            state_path,
            events_path,
            account_equity_path(root, account),
            account_archive_dir(root, account),
            reason,
            datetime.now(UTC),
        )
    except RunArchiveError as exc:
        typer.echo(f"not reset: {exc}", err=True)
        raise typer.Exit(EXIT_INVALID) from None
    s = json.loads((run_dir / "summary.json").read_text(encoding="utf-8"))
    typer.echo(
        f"archived {account} run {s['run']}: {_money(s['start_equity_usd'])} -> "
        f"{_money(s['final_equity_usd'])} ({s['pnl_pct']}%), peak {_money(s['peak_equity_usd'])}, "
        f"largest drop {s['max_drawdown_pct']}%"
    )
    typer.echo(f"saved in {run_dir}; the next start begins a fresh run.")


@paper_app.command("close-all")
def paper_close_all(
    reason: str = typer.Option(..., "--reason", help="Why the trades end (journaled)."),
    account: str = typer.Option("main", "--account", help=ACCOUNT_HELP),
) -> None:
    """Close every open position at the last saved bar's close (ADR-063). Stop it first.

    Exit 2 if there is no saved run or an open coin has no saved price (nothing is closed).
    """
    from trader.perps.close_all import CloseAllError, close_all

    params = _params_or_exit(account)
    state_path, events_path = account_paths(data_root(), account)
    try:
        events = close_all(params, state_path, events_path, reason, datetime.now(UTC))
    except CloseAllError as exc:
        typer.echo(f"nothing closed: {exc}", err=True)
        raise typer.Exit(EXIT_INVALID) from None
    for e in events:
        typer.echo(f"closed {e['market']} {e['side']} at {e['exit']}: {_money(e['pnl_usd'])}")
    typer.echo(f"{account}: {len(events)} position(s) closed (simulated money)")


@paper_app.command("runs")
def paper_runs(account: str = typer.Option("main", "--account", help=ACCOUNT_HELP)) -> None:
    """List an account's past runs, including state files moved aside before ADR-041."""
    from trader.perps.runs import list_runs

    root = data_root()
    runs = list_runs(
        account_archive_dir(root, _account_or_exit(account)),
        root / "state",
        ACCOUNTS[account][1],
    )
    if not runs:
        typer.echo(f"no archived {account} runs yet")
        return
    for r in runs:
        if "error" in r:
            typer.echo(f"  {r['run']}: {r['error']}")
            continue
        trades = (
            f", {r['trades_closed']} trades ({r['stops']} stopped, {r['liquidations']} liquidated)"
            if "trades_closed" in r
            else ""
        )
        typer.echo(
            f"  {r['run']}{' (moved by hand, no equity curve)' if r.get('legacy') else ''}: "
            f"{r.get('signal')} {r.get('timeframe')}, {_money(r.get('start_equity_usd'))} -> "
            f"{_money(r.get('final_equity_usd'))} ({r.get('pnl_pct')}%), peak "
            f"{_money(r.get('peak_equity_usd'))}, largest drop {r.get('max_drawdown_pct')}%"
            f"{trades}" + (f"; reason: {r['reason']}" if r.get("reason") else "")
        )
    typer.echo("Simulated money. Results are not a forecast; profit is not guaranteed.")
