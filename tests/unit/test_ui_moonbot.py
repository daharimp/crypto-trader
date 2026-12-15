"""Moonbot account on the dashboard (ADR-067): read-only view of the meme paper bot's files."""

from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from tests.perps_support import fixture_params
from trader.ui.meme import MemeFeed
from trader.ui.moonbot import moonbot_payload, starting_balance
from trader.ui.server import Sources, serve

ROOT = Path(__file__).resolve().parents[2]
RUN = "2026-12-15T02:00:00+00:00"


def _summary(tmp: Path, **over: Any) -> Path:
    s = {
        "equity_usd": 10_310.5,
        "cash_usd": 9_310.5,
        "run_start": RUN,
        "updated_utc": "2026-12-15T05:00:00+00:00",
        "closed_trades": 2,
        "win_rate": 0.5,
        "net_pnl_usd": 310.5,
        "smart_wallets": 4,
        "scam_wallets": 7,
        "open": [
            {
                "pool": "POOL1",
                "token": "TOK1",
                "opened": "2026-12-15T04:00:00+00:00",
                "entry_price": 0.0001,
                "tokens": 10_000_000.0,
                "cost_usd": 1000.0,
                "stop_price": 0.000065,
                "stage": 1,
                "wallets": ["w1", "w2"],
                "realized_usd": 600.0,
            }
        ],
        **over,
    }
    p = tmp / "state" / "moonbot-summary.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(s))
    return p


def _journal(tmp: Path, rows: list[Any]) -> Path:
    p = tmp / "logs" / "moonbot-events.jsonl"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("".join((r if isinstance(r, str) else json.dumps(r)) + "\n" for r in rows))
    return p


ROWS: list[Any] = [
    # An earlier run's close: left out of this run.
    {"ts": "2026-12-14T10:00:00+00:00", "type": "CLOSED", "pool": "OLD", "pnl_usd": -999.0},
    {"ts": "2026-12-15T02:10:00+00:00", "type": "OPENED", "pool": "POOL2", "liquidity_usd": 80000},
    {"ts": "2026-12-15T02:30:00+00:00", "type": "SKIPPED", "pool": "POOL3"},
    "{not json",
    {
        "ts": "2026-12-15T03:00:00+00:00",
        "type": "CLOSED",
        "pool": "POOL2",
        "opened": "2026-12-15T02:10:00+00:00",
        "pnl_usd": 500.0,
        "pnl_pct": 50.0,
        "reason": "ladder_done",
        "stage": 2,
    },
    {"ts": "2026-12-15T04:00:00+00:00", "type": "OPENED", "pool": "POOL1", "liquidity_usd": 120000},
    {
        "ts": "2026-12-15T04:30:00+00:00",
        "type": "CLOSED",
        "pool": "POOL4",
        "pnl_usd": -189.5,
        "reason": "rug",
        "stage": 0,
    },
]


def test_moonbot_payload_value_line_positions_and_trades(tmp_path: Path) -> None:
    out = moonbot_payload(
        _summary(tmp_path),
        _journal(tmp_path, ROWS),
        10_000.0,
        names={"POOL1": "PEPE2 / SOL", "POOL2": "CAT / SOL"}.get,  # type: ignore[arg-type]
        price={"POOL1": 0.00008}.get,
    )
    assert out is not None
    assert out["start_equity_usd"] == 10_000.0 and out["started_at"] == RUN
    # Start, then one point per closed trade of this run only.
    assert [p["equity_usd"] for p in out["equity"]] == [10_000.0, 10_500.0, 10_310.5]
    assert out["skipped"] == 1 and out["smart_wallets"] == 4 and out["scam_wallets"] == 7
    (pos,) = out["positions"]
    assert pos["name"] == "PEPE2 / SOL" and pos["tps_hit"] == 1 and pos["wallets"] == 2
    assert pos["worth_usd"] == 800.0 and pos["liquidity_usd"] == 120000
    assert pos["pnl_usd"] == 400.0  # worth 800 + banked 600 - cost 1000
    assert [t["pool"] for t in out["trades"]] == ["POOL4", "POOL2"]  # newest first
    assert out["trades"][0]["reason"] == "rug" and out["trades"][1]["name"] == "CAT / SOL"


def test_moonbot_payload_none_before_first_run_and_no_price(tmp_path: Path) -> None:
    assert moonbot_payload(tmp_path / "missing.json", tmp_path / "none.jsonl", 10_000.0) is None
    out = moonbot_payload(_summary(tmp_path), tmp_path / "none.jsonl", None)
    assert out is not None and out["equity"] == [] and out["trades"] == []
    (pos,) = out["positions"]
    assert pos["price_now"] is None and pos["worth_usd"] is None and pos["pnl_usd"] is None


def test_moonbot_payload_bad_summary_raises_for_the_route(tmp_path: Path) -> None:
    p = _summary(tmp_path)
    p.write_text("{half")
    with pytest.raises(ValueError):
        moonbot_payload(p, tmp_path / "none.jsonl", 10_000.0)


def test_starting_balance_approved_only(tmp_path: Path) -> None:
    assert starting_balance(ROOT / "configs" / "meme" / "moonbot.yaml") == 10_000.0
    assert starting_balance(tmp_path / "missing.yaml") is None
    tbd = tmp_path / "moonbot.yaml"
    text = (ROOT / "configs" / "meme" / "moonbot.yaml").read_text()
    tbd.write_text(
        text.replace(
            "starting_balance_usd: {value: 10000, status: approved",
            "starting_balance_usd: {value: TBD, status: unresolved",
        )
    )
    assert starting_balance(tbd) is None


def test_meme_feed_lookup_names_and_prices(tmp_path: Path) -> None:
    state = tmp_path / "state" / "meme-recorder.json"
    state.parent.mkdir(parents=True)
    state.write_text(json.dumps({"pools": {}, "last_ok_utc": RUN}))
    assert MemeFeed(state, tmp_path / "meme").lookup() == ({}, {})


@pytest.fixture
def served() -> Iterator[Any]:
    servers: list[Any] = []

    def start(src: Sources) -> str:
        httpd = serve(src, "127.0.0.1", 0)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        servers.append(httpd)
        return f"http://127.0.0.1:{httpd.server_address[1]}"

    yield start
    for s in servers:
        s.shutdown()


def _src(**kw: Any) -> Sources:
    return Sources(
        lambda: {"kill_switch": None, "sessions": []}, lambda s, t: [], fixture_params, dict, **kw
    )


def _get(url: str) -> tuple[int, Any]:
    try:
        with urllib.request.urlopen(url, timeout=10) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())


def test_moonbot_route_running_not_running_and_error(served: Any) -> None:
    assert _get(served(_src(moonbot=lambda: {"equity_usd": 1})) + "/api/moonbot") == (
        200,
        {"running": True, "equity_usd": 1},
    )
    assert _get(served(_src()) + "/api/moonbot") == (200, {"running": False})

    def broken() -> dict[str, Any]:
        raise ValueError("bad summary")

    code, body = _get(served(_src(moonbot=broken)) + "/api/moonbot")
    assert code == 502 and "bad summary" in body["error"]


def test_moonbot_payload_starting_while_a_new_run_replays(tmp_path: Path) -> None:
    state = tmp_path / "state" / "moonbot.json"
    state.parent.mkdir(parents=True)
    missing = tmp_path / "state" / "moonbot-summary.json"
    # No state file either: Moonbot never ran here.
    assert moonbot_payload(missing, tmp_path / "none.jsonl", 10_000.0, state_path=state) is None
    state.write_text(json.dumps({"run_start": RUN, "version": 4}))
    out = moonbot_payload(missing, tmp_path / "none.jsonl", 10_000.0, state_path=state)
    assert out == {"starting": True, "started_at": RUN, "start_equity_usd": 10_000.0}
    state.write_text("{half")  # a torn write still reads as starting, without a time
    out = moonbot_payload(missing, tmp_path / "none.jsonl", 10_000.0, state_path=state)
    assert out is not None and out["starting"] is True and out["started_at"] is None
