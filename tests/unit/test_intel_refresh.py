"""Hourly market-intel refresh from the perps main loops (ADR-073 amendment)."""

from __future__ import annotations

import fcntl
import json
import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from trader.intel import refresh

NOW = datetime(2026, 12, 17, 20, 3, tzinfo=UTC)


def _post(calls: list[str]) -> Any:
    def post(body: dict[str, Any]) -> Any:
        calls.append(body["type"])
        if body["type"] == "metaAndAssetCtxs":
            return [{"universe": [{"name": "BTC"}]}, [{"markPx": "100", "prevDayPx": "100"}]]
        if body["type"] == "candleSnapshot":
            return []
        return {"levels": [[], []]}

    return post


def _save(root: Path, as_of: datetime) -> None:
    (root / "state").mkdir(parents=True, exist_ok=True)
    (root / "state" / "market-intel.json").write_text(json.dumps({"as_of_utc": as_of.isoformat()}))


def _as_of(root: Path) -> str:
    return str(json.loads((root / "state" / "market-intel.json").read_text())["as_of_utc"])


def test_a_snapshot_from_an_earlier_hour_is_refreshed(tmp_path: Path) -> None:
    _save(tmp_path, datetime(2026, 12, 17, 16, 7, tzinfo=UTC))  # the Dec 17 stall
    calls: list[str] = []
    assert refresh.refresh_if_stale(tmp_path, ["BTC"], None, _post(calls), lambda: NOW)
    assert calls and _as_of(tmp_path) == NOW.isoformat()
    assert (tmp_path / "logs" / "market-intel.jsonl").exists()


def test_no_snapshot_yet_takes_one(tmp_path: Path) -> None:
    calls: list[str] = []
    assert refresh.refresh_if_stale(tmp_path, ["BTC"], None, _post(calls), lambda: NOW)
    assert _as_of(tmp_path) == NOW.isoformat()


def test_one_already_taken_this_hour_is_kept(tmp_path: Path) -> None:
    _save(tmp_path, NOW.replace(minute=0, second=5))
    calls: list[str] = []
    assert not refresh.refresh_if_stale(tmp_path, ["BTC"], None, _post(calls), lambda: NOW)
    assert calls == []


@pytest.mark.parametrize("text", ["not json", "{}", '{"as_of_utc": "soon"}'])
def test_a_broken_snapshot_is_replaced(tmp_path: Path, text: str) -> None:
    (tmp_path / "state").mkdir()
    (tmp_path / "state" / "market-intel.json").write_text(text)
    assert refresh.refresh_if_stale(tmp_path, ["BTC"], None, _post([]), lambda: NOW)


def test_a_snapshot_far_in_the_future_is_replaced(tmp_path: Path) -> None:
    _save(tmp_path, NOW + timedelta(hours=2))
    assert refresh.refresh_if_stale(tmp_path, ["BTC"], None, _post([]), lambda: NOW)


def test_another_service_holding_the_lock_makes_this_one_skip(tmp_path: Path) -> None:
    (tmp_path / "state").mkdir()
    with (tmp_path / "state" / "market-intel.lock").open("a") as held:
        fcntl.flock(held, fcntl.LOCK_EX)
        calls: list[str] = []
        assert not refresh.refresh_if_stale(tmp_path, ["BTC"], None, _post(calls), lambda: NOW)
        assert calls == []
    assert refresh.refresh_if_stale(tmp_path, ["BTC"], None, _post([]), lambda: NOW)


def test_a_venue_outage_still_writes_a_snapshot_marked_unknown(tmp_path: Path) -> None:
    def down(body: dict[str, Any]) -> Any:
        raise OSError("down")

    assert refresh.refresh_if_stale(tmp_path, ["BTC"], None, down, lambda: NOW)
    saved = json.loads((tmp_path / "state" / "market-intel.json").read_text())
    assert saved["coins"]["BTC"] == {"errors": ["venue unavailable"]}


def test_the_main_loop_refresher_never_raises(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from trader.cli import perps as cli

    def boom(*_: Any, **__: Any) -> bool:
        raise RuntimeError("disk full")

    monkeypatch.setattr(refresh, "refresh_if_stale", boom)
    monkeypatch.setattr(cli, "data_root", lambda: tmp_path)
    monkeypatch.setattr(cli, "_traded_coins", lambda params: ["BTC"])
    run = cli._intel_refresher(object())  # type: ignore[arg-type]
    for _ in range(2):  # warned once, never raises into the loop
        run()
        for t in threading.enumerate():
            if t.name == "market-intel":
                t.join(5)


def test_the_main_loop_refresher_runs_in_the_background(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from trader.cli import perps as cli

    gate = threading.Event()
    calls: list[int] = []

    def slow(*_: Any, **__: Any) -> bool:
        calls.append(1)
        gate.wait(5)
        return True

    monkeypatch.setattr(refresh, "refresh_if_stale", slow)
    monkeypatch.setattr(cli, "data_root", lambda: tmp_path)
    monkeypatch.setattr(cli, "_traded_coins", lambda params: ["BTC"])
    run = cli._intel_refresher(object())  # type: ignore[arg-type]
    run()  # returns at once although the refresh is still going
    run()  # skipped: one refresh at a time
    gate.set()
    for t in threading.enumerate():
        if t.name == "market-intel":
            t.join(5)
    assert calls == [1]


def test_concurrent_writers_use_their_own_temp_files(tmp_path: Path) -> None:
    from trader.intel import market

    target = tmp_path / "state" / "market-intel.json"
    assert market._tmp_for(target) != target.with_suffix(".tmp")
    assert market._tmp_for(target).parent == target.parent
