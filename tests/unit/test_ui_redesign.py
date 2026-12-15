"""Redesigned dashboard (ADR-068): meme recorder panel, bar-by-bar equity, position stops."""

from __future__ import annotations

import gzip
import json
import threading
import urllib.request
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from tests.perps_support import fixture_params
from trader.ui.data import position_stops, read_equity_bars
from trader.ui.meme import SNAPSHOT_TAIL_BYTES, MemeFeed
from trader.ui.server import Sources, serve

NOW = datetime(2026, 12, 14, 23, 25, tzinfo=UTC)
STATIC = Path(__file__).resolve().parents[2] / "src" / "trader" / "ui" / "static"


def _line(e: dict[str, Any]) -> str:
    return json.dumps(e, separators=(",", ":")) + "\n"


def _state(tmp: Path, pools: dict[str, Any], last_ok: str = "2026-12-14T23:20:00+00:00") -> Path:
    p = tmp / "state" / "meme-recorder.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(
        json.dumps(
            {
                "pools": pools,
                "last_ok_utc": last_ok,
                "last_cycle_utc": last_ok,
                "counts": {"pools_seen": 2, "snapshots": 9},
                "failures": {"trades": 1},
            }
        )
    )
    return p


def _pool(created: str, peak: float) -> dict[str, Any]:
    return {
        "token": "TOKEN" + created[-6:-1],
        "created_utc": created,
        "seen_utc": created,
        "peak_liquidity_usd": peak,
        "last_price_usd": 0.001,
        "safety_done": 1,
        "trades_done": 0,
        "tx": ["a", "b"],
    }


def test_meme_feed_joins_state_names_snapshots_and_safety(tmp_path: Path) -> None:
    state = _state(
        tmp_path,
        {
            "P1": _pool("2026-12-14T22:00:00Z", 50_000.0),
            "P2": _pool("2026-12-14T23:00:00Z", 90_000),
        },
    )
    logs = tmp_path / "meme" / "recorder"
    logs.mkdir(parents=True)
    (logs / "2026-12-14.jsonl").write_text(
        _line({"type": "POOL_SEEN", "pool": "P1", "name": "FROG / SOL"})
        + _line({"type": "SNAPSHOT", "pool": "P1", "liquidity_usd": 5_000.0, "buys_h1": 9})
        + _line({"type": "SAFETY", "pool": "P1", "rugged": True, "risks": [{"name": "Mutable"}]})
        + _line({"type": "TRADES", "pool": "P1", "trades": []})
        + _line({"type": "SNAPSHOT", "pool": "GONE", "liquidity_usd": 1.0})
        + '{"type":"SNAPSHOT","pool":"P2"'  # half-written last line: read next time
    )
    out = MemeFeed(state, logs).payload(NOW)
    assert out is not None and out["healthy"] and out["tracked"] == 2
    assert [p["pool"] for p in out["pools"]] == ["P2", "P1"]  # deepest liquidity first
    p1 = out["pools"][1]
    assert p1["name"] == "FROG / SOL" and p1["age_min"] == 85 and p1["rugged"] is True
    assert p1["liquidity_from_peak_pct"] == -90.0 and p1["risks"] == ["Mutable"]
    assert "tx" not in p1  # the trade hashes stay on the server
    assert out["flags"] == {"rugged": 1, "vanished": 0, "liquidity_down_80": 1}


def test_meme_feed_reads_new_lines_only_and_yesterday_names(tmp_path: Path) -> None:
    state = _state(tmp_path, {"P1": _pool("2026-12-13T23:00:00Z", 10_000.0)})
    logs = tmp_path / "meme" / "recorder"
    logs.mkdir(parents=True)
    with gzip.open(logs / "2026-12-13.jsonl.gz", "wt") as fh:
        fh.write(_line({"type": "POOL_SEEN", "pool": "P1", "name": "OLD / SOL"}))
    today = logs / "2026-12-14.jsonl"
    today.write_text(_line({"type": "SNAPSHOT", "pool": "P1", "liquidity_usd": 9_000.0}))
    feed = MemeFeed(state, logs)
    assert feed.payload(NOW)["pools"][0]["name"] == "OLD / SOL"  # type: ignore[index]
    with today.open("a") as fh:
        fh.write(_line({"type": "SNAPSHOT", "pool": "P1", "liquidity_usd": 2_000.0}))
    row = feed.payload(NOW)["pools"][0]  # type: ignore[index]
    assert row["liquidity_usd"] == 2_000.0 and row["liquidity_from_peak_pct"] == -80.0


def test_meme_feed_skips_old_snapshots_on_a_large_first_read(tmp_path: Path) -> None:
    state = _state(tmp_path, {"P1": _pool("2026-12-14T22:00:00Z", 10_000.0)})
    logs = tmp_path / "meme" / "recorder"
    logs.mkdir(parents=True)
    filler = _line({"type": "SNAPSHOT", "pool": "P1", "liquidity_usd": 1.0})
    n = SNAPSHOT_TAIL_BYTES // len(filler) + 10
    (logs / "2026-12-14.jsonl").write_text(
        _line({"type": "POOL_SEEN", "pool": "P1", "name": "EARLY / SOL"})
        + filler * n
        + _line({"type": "SNAPSHOT", "pool": "P1", "liquidity_usd": 7_000.0})
    )
    row = MemeFeed(state, logs).payload(NOW)["pools"][0]  # type: ignore[index]
    assert row["name"] == "EARLY / SOL" and row["liquidity_usd"] == 7_000.0


def test_meme_feed_none_before_first_run_and_quiet_when_stale(tmp_path: Path) -> None:
    logs = tmp_path / "meme" / "recorder"
    assert MemeFeed(tmp_path / "state" / "meme-recorder.json", logs).payload(NOW) is None
    state = _state(tmp_path, {}, last_ok="2026-12-14T22:00:00+00:00")
    out = MemeFeed(state, logs).payload(NOW)  # no log folder at all
    assert out is not None and out["healthy"] is False and out["minutes_since_ok"] == 85.0
    assert out["pools"] == []


def test_meme_feed_bad_state_raises_for_the_route_to_report(tmp_path: Path) -> None:
    p = tmp_path / "state" / "meme-recorder.json"
    p.parent.mkdir(parents=True)
    p.write_text("{not json")
    with pytest.raises(ValueError):
        MemeFeed(p, tmp_path).payload(NOW)


def test_read_equity_bars_newest_kept_and_bad_lines_skipped(tmp_path: Path) -> None:
    f = tmp_path / "perps-paper-equity.jsonl"
    assert read_equity_bars(f) == []
    rows = [
        {"at_utc": f"2026-12-1{i}T00:00:00+00:00", "equity_usd": f"{2500 + i}"} for i in range(5)
    ]
    f.write_text("".join(_line(r) for r in rows) + "garbage\n" + _line({"at_utc": "x"}))
    assert read_equity_bars(f) == rows
    assert read_equity_bars(f, limit=4) == rows[3:]  # the newest 4 lines, 2 unreadable


def test_position_stops_prefer_moved_stop_and_allow_none(tmp_path: Path) -> None:
    f = tmp_path / "perps-degen.json"
    assert position_stops(f) == {}
    f.write_text(
        json.dumps(
            {
                "account": {
                    "positions": {
                        "SOL": {"initial_stop": "59.9", "moved_stop": "58.3", "tps_hit": 1},
                        "ZEC": {"initial_stop": "700"},
                        "BTC": {"initial_stop": None},
                    }
                }
            }
        )
    )
    assert position_stops(f) == {
        "SOL": {"stop_price": "58.3", "tps_hit": 1},
        "ZEC": {"stop_price": "700", "tps_hit": 0},
        "BTC": {"stop_price": None, "tps_hit": 0},
    }
    f.write_text("[]")
    assert position_stops(f) == {}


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


def _json(url: str) -> Any:
    with urllib.request.urlopen(url, timeout=10) as r:
        return json.loads(r.read())


def test_meme_route_and_new_scripts_served(served: Any) -> None:
    base = served(_src(meme=lambda: {"tracked": 3}))
    assert _json(base + "/api/meme-recorder") == {"running": True, "tracked": 3}
    assert _json(served(_src()) + "/api/meme-recorder") == {"running": False}
    for name in ("overview.js", "meme.js"):
        with urllib.request.urlopen(f"{base}/{name}", timeout=10) as r:
            assert r.headers["Content-Type"].startswith("text/javascript") and r.read()
    page = (STATIC / "index.html").read_text()
    assert 'data-page="meme"' in page and 'id="meme"' in page and "/meme.js" in page
    # The leverage accounts, Moonbot and All; spot left at the owner's request (ADR-068).
    for v in ("perps", "degen", "spotperps", "moon", "all"):
        assert f'data-v="{v}"' in page
    assert 'data-v="spot"' not in page
