"""Read-only dashboard HTTP server (ADR-026). GET only; binds to localhost by default."""

from __future__ import annotations

import json
import re
import threading
import time
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import resources
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from trader.perps.backtest import Bar

from .data import (
    MARKETS,
    TIMEFRAMES,
    Fetcher,
    candles_payload,
    fetch_bars,
    kraken_has,
    perps_payload,
    watch_payload,
)
from .live import STREAM_SECONDS, LiveFeed, StreamGate, stream_messages

# Reason: the only static files served, by exact name; no path from the request reaches disk.
STATIC = {
    "/": ("index.html", "text/html"),
    "/index.html": ("index.html", "text/html"),
    "/app.css": ("app.css", "text/css"),
    "/theme.js": ("theme.js", "text/javascript"),
    "/desk.js": ("desk.js", "text/javascript"),
    "/views.js": ("views.js", "text/javascript"),
    "/markets.js": ("markets.js", "text/javascript"),
    "/overview.js": ("overview.js", "text/javascript"),
    "/meme.js": ("meme.js", "text/javascript"),
    "/trade.js": ("trade.js", "text/javascript"),
    "/live.js": ("live.js", "text/javascript"),
    **{
        f"/fonts/{name}-latin-wght-normal.woff2": (
            f"fonts/{name}-latin-wght-normal.woff2",
            "font/woff2",
        )
        for name in ("bricolage-grotesque", "instrument-sans", "jetbrains-mono")
    },
    "/fonts/FONT-LICENSES.txt": ("fonts/FONT-LICENSES.txt", "text/plain"),
    "/vendor/lightweight-charts-4.2.0.js": (
        "vendor/lightweight-charts-4.2.0.js",
        "text/javascript",
    ),
    "/vendor/LIGHTWEIGHT-CHARTS-LICENSE.txt": (
        "vendor/LIGHTWEIGHT-CHARTS-LICENSE.txt",
        "text/plain",
    ),
}

CACHE_SECONDS = 60
# Paper perps account routes -> the Sources reader for each (ADR-038, ADR-051), plus the meme
# recorder summary (ADR-067); each answers {"running": false} until its source has run.
ACCOUNT_ROUTES = {
    "/api/perps-paper": "perps_paper",
    "/api/perps-degen": "perps_degen",
    "/api/perps-top10": "perps_top10",
    "/api/perps-spot-perps": "perps_spot_perps",
    "/api/meme-recorder": "meme",
    "/api/moonbot": "moonbot",
}
# ADR-075: the $500 twins, served from Sources.twins under /api/twin/<name>.
TWIN_PREFIX = "/api/twin/"
# Reason: a client (or the Tailscale proxy) that opens a connection and never finishes its
# request would otherwise hold a server thread forever; enough of those and the page hangs.
REQUEST_TIMEOUT_SECONDS = 30
# ADR-079: a trade is named by its account, coin and opening time; nothing else reaches disk.
_COIN = re.compile(r"^[A-Z0-9]{2,12}$")
_STAMP = re.compile(r"^\d{4}-\d\d-\d\dT[\d:.]+(\+00:00|Z)?$")


class Sources:
    """Everything the server reads, injectable for tests."""

    def __init__(
        self,
        status: Callable[[], dict[str, Any]],
        fetch: Fetcher,
        perps_params: Callable[[], Any],
        prices: Callable[[], dict[str, Any]],
        perps_paper: Callable[[], dict[str, Any] | None] = lambda: None,
        perps_degen: Callable[[], dict[str, Any] | None] = lambda: None,
        perps_top10: Callable[[], dict[str, Any] | None] = lambda: None,
        top10_markets: Callable[[], list[str]] = list,
        perps_spot_perps: Callable[[], dict[str, Any] | None] = lambda: None,
        meme: Callable[[], dict[str, Any] | None] = lambda: None,
        moonbot: Callable[[], dict[str, Any] | None] = lambda: None,
        twins: dict[str, Callable[[], dict[str, Any] | None]] | None = None,
        trade: Callable[[str, str, str], dict[str, Any] | None] | None = None,
        trade_accounts: frozenset[str] = frozenset(),
        live_logs: dict[str, Path] | None = None,
        stream_seconds: float | None = None,
    ) -> None:
        """
        Store the readers.

        Args:
            status (Callable): Returns the session snapshot.
            fetch (Fetcher): Public candle fetcher.
            perps_params (Callable): Loads approved perps parameters (may raise).
            prices (Callable): Returns live Jupiter prices.
            perps_paper (Callable): Returns the forward paper perps account summary, or None
                when that session has not run yet.
            perps_degen (Callable): The same for the second, degen paper account (ADR-038).
            perps_top10 (Callable): The same for the ten-coin hourly account (ADR-051).
            top10_markets (Callable): The ten-coin account's markets, for its prices.
            perps_spot_perps (Callable): The same for the spot-perps account (ADR-044).
            meme (Callable): The meme recorder summary (ADR-067), or None when it never ran.
            moonbot (Callable): The Moonbot paper account (ADR-069, ADR-067), or None.
            twins (dict | None): $500 twin accounts by name (ADR-075), e.g. ``main-500``.
            trade (Callable | None): One trade for the trade chart (ADR-079), called with
                account, coin and opening time; None when that trade is not in the log.
            trade_accounts (frozenset[str]): The account names ``trade`` accepts.
            live_logs (dict | None): Account name to event log, for ``/api/stream``.
            stream_seconds (float | None): How long one stream lasts (tests shorten it).
        """
        self.status, self.fetch, self.perps_params, self.prices = (
            status,
            fetch,
            perps_params,
            prices,
        )
        self.perps_paper = perps_paper
        self.perps_degen = perps_degen
        self.perps_top10 = perps_top10
        self.top10_markets = top10_markets
        self.perps_spot_perps = perps_spot_perps
        self.meme = meme
        self.moonbot = moonbot
        self.twins = twins or {}
        self.trade = trade
        self.trade_accounts = trade_accounts
        self.live_logs = live_logs or {}
        self.stream_seconds = stream_seconds
        self.gate = StreamGate()
        self._cache: dict[tuple[str, str], tuple[float, list[list[float]]]] = {}
        self._locks: dict[tuple[str, str], threading.Lock] = {}
        self._locks_guard = threading.Lock()

    def _lock(self, key: tuple[str, str]) -> threading.Lock:
        with self._locks_guard:
            return self._locks.setdefault(key, threading.Lock())

    def rows(self, symbol: str, timeframe: str) -> list[list[float]]:
        """
        Cached raw public candles (one fetch per symbol and timeframe per minute).

        Concurrent requests for the same candles wait for one fetch instead of each calling
        Kraken. If a refresh fails, the last good candles are served (they carry their own
        timestamps, so the page still shows how old they are); with none cached, it raises.
        """
        key = (symbol, timeframe)
        with self._lock(key):
            hit = self._cache.get(key)
            if hit and time.monotonic() - hit[0] < CACHE_SECONDS:
                return hit[1]
            try:
                rows = self.fetch(symbol, timeframe)
            except Exception:
                if hit:
                    return hit[1]
                raise
            self._cache[key] = (time.monotonic(), rows)
            return rows

    def bars(self, market: str, timeframe: str) -> list[Bar]:
        """Complete bars for one market, from the cached candles."""
        return fetch_bars(self.rows, market, timeframe)

    def watch(self) -> list[dict[str, Any]]:
        """Watchlist rows for every market; a market whose data fails is left out."""
        bars: dict[str, list[Bar]] = {}
        last: dict[str, float] = {}
        for market, symbol in MARKETS.items():
            try:
                rows = self.rows(symbol, "4h")
                bars[market] = fetch_bars(self.rows, market, "4h")
            except (OSError, ValueError, KeyError, StopIteration):
                continue
            if rows:
                # Reason: the last row is the still-forming candle; its close is the latest price.
                last[market] = float(rows[-1][4])
        return watch_payload(bars, last)

    def quotes(self) -> dict[str, float]:
        """
        Latest public Kraken price of each ten-coin account market (ADR-055).

        Reads the still-forming 4h candle, the same cached rows the watchlist uses, so BTC,
        ETH, SOL and XRP cost no extra request and a failed refresh serves the last good
        price. A market whose data fails with nothing cached is left out.

        Returns:
            dict[str, float]: ``{market: price}``.
        """
        prices: dict[str, float] = {}
        for market in self.top10_markets():
            symbol = f"{market}/USD"
            if not kraken_has(symbol):
                continue
            try:
                rows = self.rows(symbol, "4h")
            except (OSError, ValueError, KeyError, StopIteration):
                continue
            if rows:
                prices[market] = float(rows[-1][4])
        return prices


def make_handler(src: Sources) -> type[BaseHTTPRequestHandler]:
    """
    Build the request handler class bound to ``src``.

    Args:
        src (Sources): Data readers.

    Returns:
        type[BaseHTTPRequestHandler]: Handler class.
    """

    class Handler(BaseHTTPRequestHandler):
        server_version = "trader-ui"
        timeout = REQUEST_TIMEOUT_SECONDS

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return  # Reason: keep request lines out of the trading logs.

        def _send(self, code: int, body: bytes, ctype: str) -> None:
            try:
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.end_headers()
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError, TimeoutError):
                # Reason: the phone left (app switch, lock screen); nothing to send it.
                self.close_connection = True

        def _json(self, code: int, obj: Any) -> None:
            self._send(code, json.dumps(obj).encode(), "application/json")

        def do_GET(self) -> None:  # noqa: N802 - http.server API
            url = urlparse(self.path)
            q = {k: v[0] for k, v in parse_qs(url.query).items()}
            market = q.get("market", "SOL")
            tf = q.get("timeframe", "4h")
            try:
                if url.path in STATIC:
                    name, ctype = STATIC[url.path]
                    f = resources.files("trader.ui").joinpath(f"static/{name}")
                    # Reason: a charset belongs on text types only, not on a font file.
                    text = not ctype.startswith("font/")
                    self._send(200, f.read_bytes(), f"{ctype}; charset=utf-8" if text else ctype)
                elif url.path == "/api/status":
                    self._json(200, src.status())
                elif url.path == "/api/watch":
                    self._json(200, src.watch())
                elif url.path in ("/api/candles", "/api/perps"):
                    if market not in MARKETS or tf not in TIMEFRAMES:
                        self._json(400, {"error": "unknown market or timeframe"})
                        return
                    bars = src.bars(market, tf)
                    if url.path == "/api/candles":
                        self._json(200, candles_payload(bars))
                    else:
                        self._json(200, perps_payload(src.perps_params, market, bars))
                elif url.path == "/api/prices":
                    self._json(200, src.prices())
                elif url.path == "/api/top10-prices":
                    self._json(200, src.quotes())
                elif url.path == "/api/trade":
                    self._trade(q)
                elif url.path == "/api/stream":
                    self._stream()
                elif url.path in ACCOUNT_ROUTES or (
                    url.path.startswith(TWIN_PREFIX)
                    and url.path.removeprefix(TWIN_PREFIX) in src.twins
                ):
                    reader = src.twins.get(url.path.removeprefix(TWIN_PREFIX)) or getattr(
                        src, ACCOUNT_ROUTES.get(url.path, "")
                    )
                    acct = reader()
                    self._json(
                        200, {"running": False} if acct is None else {"running": True, **acct}
                    )
                else:
                    self._json(404, {"error": "not found"})
            except Exception as exc:  # noqa: BLE001 - shown on the page, never crashes the server
                self._json(502, {"error": f"{type(exc).__name__}: {exc}"})

        def _trade(self, q: dict[str, str]) -> None:
            account, coin, opened = q.get("account", ""), q.get("market", ""), q.get("opened", "")
            if (
                src.trade is None
                or account not in src.trade_accounts
                or not _COIN.match(coin)
                or not _STAMP.match(opened)
            ):
                self._json(400, {"error": "unknown account, coin or time"})
                return
            out = src.trade(account, coin, opened)
            if out is None:
                self._json(404, {"error": "that trade is not in the account's log"})
            else:
                self._json(200, out)

        def _stream(self) -> None:
            if not src.live_logs or not src.gate.enter():
                # Reason: the page then keeps its once-a-minute refresh.
                self._json(503, {"error": "live updates unavailable"})
                return
            try:
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Accel-Buffering", "no")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.end_headers()
                seconds = STREAM_SECONDS if src.stream_seconds is None else src.stream_seconds
                for chunk in stream_messages(LiveFeed(src.live_logs), seconds):
                    self.wfile.write(chunk)
                    self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError, TimeoutError, OSError):
                pass  # Reason: the page closed or the phone slept; the stream just ends.
            finally:
                src.gate.leave()
                self.close_connection = True

        def _refuse(self) -> None:
            self._json(405, {"error": "read-only dashboard: GET only"})

        do_POST = do_PUT = do_PATCH = do_DELETE = _refuse  # noqa: N815

    return Handler


def serve(src: Sources, host: str = "127.0.0.1", port: int = 8787) -> ThreadingHTTPServer:
    """
    Create the server (call ``serve_forever`` on the result).

    Args:
        src (Sources): Data readers.
        host (str): Bind address.
        port (int): Port (0 picks a free one).

    Returns:
        ThreadingHTTPServer: Server.
    """
    return ThreadingHTTPServer((host, port), make_handler(src))
