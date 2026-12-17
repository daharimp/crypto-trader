"""Dashboard server: the trade chart route and the live stream (ADR-079)."""

from __future__ import annotations

import json
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from tests.perps_support import fixture_params
from trader.ui.server import Sources, serve

OPENED = "2026-12-15T04:00:00.123+00:00"


@pytest.fixture
def served(tmp_path: Path) -> Iterator[tuple[str, Path, list[tuple[str, str, str]]]]:
    log = tmp_path / "perps-paper-events.jsonl"
    log.write_text("")
    asked: list[tuple[str, str, str]] = []

    def trade(account: str, coin: str, opened: str) -> dict[str, Any] | None:
        asked.append((account, coin, opened))
        return {"market": coin, "markers": []} if opened == OPENED else None

    src = Sources(
        lambda: {"kill_switch": None, "sessions": []},
        lambda s, t: [],
        fixture_params,
        dict,
        trade=trade,
        trade_accounts=frozenset({"main"}),
        live_logs={"main": log},
        stream_seconds=3,
    )
    httpd = serve(src, "127.0.0.1", 0)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}", log, asked
    httpd.shutdown()


def _get(url: str) -> tuple[int, bytes]:
    try:
        with urllib.request.urlopen(url, timeout=10) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


def _q(**kw: str) -> str:
    return urllib.parse.urlencode(kw)


def test_trade_route_found_and_not_found(served: tuple[str, Path, list[Any]]) -> None:
    base, _, asked = served
    code, body = _get(f"{base}/api/trade?{_q(account='main', market='SOL', opened=OPENED)}")
    assert code == 200 and json.loads(body)["market"] == "SOL"
    assert asked == [("main", "SOL", OPENED)]
    code, _ = _get(
        f"{base}/api/trade?{_q(account='main', market='SOL', opened='2026-01-01T00:00:00')}"
    )
    assert code == 404


@pytest.mark.parametrize(
    "params",
    [
        {"account": "nope", "market": "SOL", "opened": OPENED},
        {"account": "main", "market": "../etc", "opened": OPENED},
        {"account": "main", "market": "SOL", "opened": "../../x"},
        {"account": "main", "market": "SOL"},
    ],
)
def test_trade_route_refuses_bad_names(
    served: tuple[str, Path, list[Any]], params: dict[str, str]
) -> None:
    base, _, asked = served
    assert _get(f"{base}/api/trade?{_q(**params)}")[0] == 400
    assert asked == []


def test_stream_sends_new_events(served: tuple[str, Path, list[Any]]) -> None:
    base, log, _ = served
    got: list[bytes] = []

    def read() -> None:
        with urllib.request.urlopen(base + "/api/stream", timeout=10) as r:
            assert r.headers["Content-Type"].startswith("text/event-stream")
            got.append(r.read())

    t = threading.Thread(target=read)
    t.start()
    time.sleep(0.5)
    with log.open("a") as f:
        f.write(json.dumps({"event": "CLOSED", "at_utc": "x", "market": "SOL"}) + "\n")
    t.join(15)
    assert got and b"event: hello" in got[0] and b'"CLOSED"' in got[0]


def test_stream_still_read_only(served: tuple[str, Path, list[Any]]) -> None:
    base, _, _ = served
    req = urllib.request.Request(base + "/api/stream", data=b"x", method="POST")
    with pytest.raises(urllib.error.HTTPError) as e:
        urllib.request.urlopen(req, timeout=5)
    assert e.value.code == 405
