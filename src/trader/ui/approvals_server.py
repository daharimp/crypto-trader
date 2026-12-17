"""One-tap trade approval page (ADR-088). Paper only.

A separate server from the read-only dashboard (``server.py``, which stays GET-only). It is
the only writer of taps and of the auto-take threshold, and it writes nothing else: every
write goes through ``write_answer`` / ``write_threshold`` in ``trader.perps.approvals``,
which check the proposal and its token first. A tap can only take or skip a proposal; the
bot still sizes the trade and sets its stop.

Every route is accepted with and without a leading ``/approve`` (Tailscale serve may or may
not strip the mount path).
"""

from __future__ import annotations

import json
import re
from dataclasses import asdict
from datetime import UTC, datetime
from decimal import Decimal
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from trader.perps.approvals import (
    ACTIONS,
    ApprovalSettings,
    ApprovalStore,
    write_answer,
    write_threshold,
)

from .approvals_page import PAGE

PREFIX = "/approve"
ACCOUNT = re.compile(r"^[a-z0-9-]{1,40}$")
PROPOSAL_ID = re.compile(r"^[A-Za-z0-9-]{1,80}$")
MAX_TOKEN = 128
# Reason: requests carry everything in the query string; a body is read and dropped, and a
# large one is refused so a client cannot make the server hold memory.
MAX_BODY = 4096
REQUEST_TIMEOUT_SECONDS = 30
# Reason: the page is self-contained; nothing may load from or post to anywhere else.
CSP = (
    "default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; "
    "connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
)


def _threshold(store: ApprovalStore, raw: dict[str, Any]) -> int:
    """The account's threshold now: the page's setting, else the value in the bot's file."""
    s = raw.get("settings") or {}
    try:
        file_value = int(s.get("auto_take_min_confidence", 101))
        settings = ApprovalSettings(
            wait_minutes=int(s.get("wait_minutes", 10)),
            auto_take_min_confidence=file_value if 0 <= file_value <= 101 else 101,
            max_drift_r=Decimal(str(s.get("max_drift_r", "1"))),
        )
    except (ValueError, TypeError, ArithmeticError):
        # Reason: a damaged file must never show auto-take as on.
        settings = ApprovalSettings(10, 101, Decimal(1))
    return store.threshold(settings)


def account_state(root: Path, account: str) -> dict[str, Any]:
    """
    One account's approval file for the page, tokens kept (the page needs them to tap).

    Args:
        root (Path): ``data/approvals``.
        account (str): Account name.

    Returns:
        dict[str, Any]: ``{"account", "settings", "threshold", "pending", "recent"}``.
    """
    store = ApprovalStore(root, account)
    try:
        raw = json.loads(store.path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            raw = {}
    except (OSError, ValueError):
        raw = {}
    pending, recent = store.load()
    return {
        "account": account,
        "settings": raw.get("settings") or {},
        "threshold": _threshold(store, raw),
        "pending": [asdict(p) for p in pending],
        "recent": [asdict(p) for p in recent],
    }


def state(root: Path) -> dict[str, Any]:
    """
    Every account with an approval file under ``root``.

    Args:
        root (Path): ``data/approvals``.

    Returns:
        dict[str, Any]: ``{"now", "accounts": [...]}``, accounts sorted by name.
    """
    names = (
        sorted(p.stem for p in root.glob("*.json") if ACCOUNT.match(p.stem))
        if root.is_dir()
        else []
    )
    return {
        "now": datetime.now(UTC).isoformat(),
        "accounts": [account_state(root, n) for n in names],
    }


def _route(path: str) -> str:
    """The route with any leading ``/approve`` taken off (``/approve`` alone is ``/``)."""
    if path == PREFIX:
        return "/"
    if path.startswith(PREFIX + "/"):
        return path[len(PREFIX) :]
    return path


def make_handler(root: Path) -> type[BaseHTTPRequestHandler]:
    """
    Build the request handler class bound to the approvals directory.

    Args:
        root (Path): ``data/approvals``.

    Returns:
        type[BaseHTTPRequestHandler]: Handler class.
    """

    class Handler(BaseHTTPRequestHandler):
        server_version = "trader-approvals"
        timeout = REQUEST_TIMEOUT_SECONDS

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return  # Reason: keep request lines (which carry tokens) out of the logs.

        def _send(self, code: int, body: bytes, ctype: str, page: bool = False) -> None:
            try:
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.send_header("Referrer-Policy", "no-referrer")
                if page:
                    self.send_header("Content-Security-Policy", CSP)
                    self.send_header("X-Frame-Options", "DENY")
                self.end_headers()
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError, TimeoutError):
                self.close_connection = True

        def _json(self, code: int, obj: Any) -> None:
            self._send(code, json.dumps(obj).encode(), "application/json")

        def do_GET(self) -> None:  # noqa: N802 - http.server API
            route = _route(urlparse(self.path).path)
            try:
                if route in ("/", "/index.html"):
                    self._send(200, PAGE.encode(), "text/html; charset=utf-8", page=True)
                elif route == "/api/state":
                    self._json(200, state(root))
                else:
                    self._json(404, {"error": "not found"})
            except Exception as exc:  # noqa: BLE001 - shown on the page, never crashes
                self._json(502, {"error": type(exc).__name__})

        def _drain_body(self) -> bool:
            """Read and drop any body; False (413 sent) when it is too large or malformed."""
            raw = self.headers.get("Content-Length")
            if raw is None:
                return True
            try:
                size = int(raw)
            except ValueError:
                size = -1
            if not 0 <= size <= MAX_BODY:
                self.close_connection = True
                self._json(413, {"error": "body too large"})
                return False
            if size:
                self.rfile.read(size)
            return True

        def _same_origin(self) -> bool:
            """
            A browser POST must come from this page; a POST with no Origin is allowed.

            Reason: ntfy's action buttons send no Origin. A cross-site page cannot make a
            browser drop the header, so this stops another site posting taps.
            """
            origin = self.headers.get("Origin")
            if origin is None:
                return True
            netloc = urlparse(origin).netloc
            hosts = {self.headers.get("Host"), self.headers.get("X-Forwarded-Host")}
            return bool(netloc) and netloc in hosts

        def do_POST(self) -> None:  # noqa: N802 - http.server API
            if not self._drain_body():
                return
            url = urlparse(self.path)
            route = _route(url.path)
            if route not in ("/api/answer", "/api/threshold"):
                self._json(404, {"error": "not found"})
                return
            if not self._same_origin():
                self._json(403, {"error": "cross-origin request refused"})
                return
            q = {k: v[0] for k, v in parse_qs(url.query).items()}
            account = q.get("account", "")
            if not ACCOUNT.match(account):
                self._json(400, {"error": "bad account"})
                return
            try:
                if route == "/api/answer":
                    self._answer(account, q)
                else:
                    self._threshold(account, q)
            except OSError as exc:
                self._json(502, {"error": type(exc).__name__})

        def _answer(self, account: str, q: dict[str, str]) -> None:
            pid, token, action = q.get("id", ""), q.get("token", ""), q.get("action", "")
            if (
                not PROPOSAL_ID.match(pid)
                or not 0 < len(token) <= MAX_TOKEN
                or action not in ACTIONS
            ):
                self._json(400, {"error": "bad id, token or action"})
                return
            if write_answer(root, account, pid, token, action):
                self._json(200, {"ok": True})
            else:
                self._json(409, {"ok": False, "error": "not pending, or wrong token"})

        def _threshold(self, account: str, q: dict[str, str]) -> None:
            raw = q.get("value", "")
            if not re.fullmatch(r"\d{1,3}", raw) or not 0 <= int(raw) <= 101:
                self._json(400, {"error": "value must be 0-100, or 101 for never"})
                return
            if write_threshold(root, account, int(raw)):
                self._json(200, {"ok": True})
            else:
                self._json(409, {"ok": False, "error": "approval is not on for that account"})

        def _refuse(self) -> None:
            self._json(405, {"error": "GET and POST only"})

        do_PUT = do_PATCH = do_DELETE = do_OPTIONS = _refuse  # noqa: N815

    return Handler


def serve(root: Path, host: str = "127.0.0.1", port: int = 8788) -> ThreadingHTTPServer:
    """
    Create the approval server (call ``serve_forever`` on the result).

    Args:
        root (Path): ``data/approvals``.
        host (str): Bind address.
        port (int): Port (0 picks a free one).

    Returns:
        ThreadingHTTPServer: Server.
    """
    return ThreadingHTTPServer((host, port), make_handler(root))
