"""ADR-094: a restarted wallet watch keeps pricing the coins the follow lane holds."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest

from trader.meme.recorder import EventLog
from trader.meme.walletwatch import WatchState, load_watch_settings
from trader.meme.watch_loop import WatchLoop

from .test_meme_follow import WATCH, _buy, _lane, _price, _run, _t


def _state() -> WatchState:
    return WatchState(load_watch_settings(WATCH))


def _summary(path: Path, mints: list[str]) -> Path:
    path.write_text(json.dumps({"open": [{"mint": m} for m in mints]}), encoding="utf-8")
    return path


def test_a_restarted_watch_prices_the_open_position_and_the_time_limit_runs(
    tmp_path: Path,
) -> None:
    lane = _lane()
    _run(lane, [_buy(0), _price(3, 1.0)])
    summary = tmp_path / "follow-summary.json"
    summary.write_text(json.dumps(lane.summary()), encoding="utf-8")

    restarted = _state()  # a new process: it remembers no buys
    assert restarted.coins_to_price(_t(600)) == []
    restarted.load_open(summary)
    assert restarted.coins_to_price(_t(1810)) == ["M1"]
    quote = {"M1": {"price_usd": 1.1, "liquidity_usd": 1_000_000.0}}
    rows = _run(lane, restarted.on_prices(quote, _t(1810)))
    assert rows[-1]["reason"] == "time_stop" and lane.positions == {}


def test_a_first_price_after_a_long_gap_closes_at_that_price() -> None:
    lane = _lane()
    _run(lane, [_buy(0), _price(3, 1.0)])
    rows = _run(lane, [_price(7 * 86_400, 0.2)])
    assert rows[-1]["type"] == "CLOSED" and rows[-1]["price"] == pytest.approx(0.2)
    assert rows[-1]["pnl_usd"] < 0


def test_held_coins_come_first_once_each_and_respect_the_cap(tmp_path: Path) -> None:
    state = _state()
    state.recent = {f"R{i}": _t(i) for i in range(100)}
    state.load_open(_summary(tmp_path / "s.json", ["OLD", "R99"]))
    coins = state.coins_to_price(_t(120))
    assert coins[:3] == ["OLD", "R99", "R98"]
    assert len(coins) == len(set(coins)) == state.s.max_priced_coins


def test_a_closed_position_is_no_longer_priced(tmp_path: Path) -> None:
    state, path = _state(), tmp_path / "s.json"
    state.load_open(_summary(path, ["OLD"]))
    state.load_open(_summary(path, []))
    assert state.coins_to_price(_t(0)) == []


@pytest.mark.parametrize("text", ["", "{", "[]", "{}", '{"open": null}', '{"open": [1]}'])
def test_an_unreadable_file_keeps_the_last_list(tmp_path: Path, text: str) -> None:
    state, path = _state(), tmp_path / "s.json"
    state.load_open(tmp_path / "missing.json")
    assert state.open_coins == []
    state.load_open(_summary(path, ["OLD"]))
    path.write_text(text, encoding="utf-8")
    state.load_open(path)
    assert state.open_coins == ["OLD"]


def test_the_loop_asks_for_the_held_coin(tmp_path: Path) -> None:
    _summary(tmp_path / "follow-summary.json", ["OLD"])

    class Dex:
        def __init__(self) -> None:
            self.asked: list[str] = []

        def pairs(self, coins: list[str], quotes: Any) -> dict[str, dict[str, Any]]:
            self.asked += coins
            return {"OLD": {"price_usd": 2.0, "liquidity_usd": 5_000.0}}

    dex = Dex()
    loop = WatchLoop(
        load_watch_settings(WATCH),
        tmp_path / "wallets.json",
        tmp_path / "meme-watch.json",
        EventLog(tmp_path / "watch"),
        dex,  # type: ignore[arg-type]
        lambda _: None,
    )

    async def _one_round() -> None:
        task = asyncio.create_task(loop._prices())
        while loop.state.counts.get("prices", 0) < 1:
            await asyncio.sleep(0.01)
        task.cancel()

    asyncio.run(asyncio.wait_for(_one_round(), timeout=10))
    assert dex.asked == ["OLD"]
    (day,) = (tmp_path / "watch").glob("*.jsonl")
    assert json.loads(day.read_text())["mint"] == "OLD"
