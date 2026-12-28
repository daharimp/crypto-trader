"""ADR-099: the hold study shadows the coins the follow lane sells and never touches the lane."""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta
from http.client import IncompleteRead
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from trader.cli.main import app
from trader.meme.follow import FollowLane
from trader.meme.follow_hold import HoldStudy, holders_kept
from trader.meme.recorder import EventLog
from trader.meme.walletwatch import WatchState, load_watch_settings
from trader.meme.watch_loop import WatchLoop

from .test_meme_follow import FOLLOW, ROOT, WATCH, _buy, _lane, _price, _sell, _t

LIQ = 1_000_000.0


def _feed(lane: FollowLane, events: list[dict[str, Any]]) -> HoldStudy:
    study = HoldStudy(lane, price_for_min=60)
    for e in events:
        study.on_event(e, lane.step(e))
    return study


def _flat(start: int, end: int, price: float = 1.0, liq: float = LIQ) -> list[dict[str, Any]]:
    return [_price(s, price, liq=liq) for s in range(start, end, 20)]


def _event(kind: str, seconds: float, **more: Any) -> dict[str, Any]:
    return {"type": kind, "ts": _t(seconds), "mint": "M1", **more}


def _other(start: int, end: int) -> list[dict[str, Any]]:
    """Another coin's prices: the feed is working."""
    return [{**_price(s, 1.0), "mint": "OTHER"} for s in range(start, end, 20)]


# The lane buys at 3 s, trades flat and sells at 1803 s on its 30-minute limit.
QUIET = [_buy(0), *_flat(3, 1804)]


def test_a_quiet_coin_that_runs_after_the_time_limit_shows_what_was_missed() -> None:
    study = _feed(
        _lane(),
        [*QUIET, _event("HOLD_WATCH", 1810), *_flat(1823, 2500), *_flat(2500, 9200, 1.8)],
    )
    row = study.rows[0]
    assert (row["reason"], row["state"], row["tracked"]) == ("time_stop", "flat_steady", True)
    assert row["results"]["hold_15m"]["end"] == "time"
    # Bought near 1.01, sold at 1.0 or at 1.8: about 80% of the buy, before fees.
    assert row["results"]["hold_15m"]["diff_pct"] == pytest.approx(78, abs=3)
    assert row["path"]["5"][0] == pytest.approx(1.0) and row["path"]["15"][0] == pytest.approx(1.8)
    group = study.summary()["groups"]["time_stop/flat_steady"]
    assert group["sales"] == 1 and group["variants"][0]["better_share"] == 1.0
    assert study.live == {} and study.summary()["watching"] == []


def test_a_pulled_pool_while_held_is_a_near_total_loss_not_a_quiet_coin() -> None:
    study = _feed(
        _lane(),
        [
            *QUIET,
            _event("HOLD_WATCH", 1810),
            *_flat(1823, 2000),
            _price(2000, 0.02, liq=500.0),
            *_other(2020, 2200),
        ],
    )
    results = study.rows[0]["results"].values()
    assert {r["end"] for r in results} == {"rug"}
    assert all(r["diff_pct"] < -90 for r in results)


@pytest.mark.parametrize("last", [_price(600, 0.01, liq=500.0), _price(600, 0.5)])
def test_rugs_and_stops_never_enter_the_study(last: dict[str, Any]) -> None:
    lane = _lane()
    study = _feed(lane, [_buy(0), *_flat(3, 600), last])
    assert lane.closed[0]["reason"] in ("rug", "stop")
    assert study.live == {} and study.rows == []


def test_a_tracked_coin_that_loses_its_price_is_dead_and_worth_zero() -> None:
    study = _feed(_lane(), [*QUIET, _event("HOLD_WATCH", 1810), *_other(1820, 4000)])
    results = study.rows[0]["results"].values()
    assert {r["end"] for r in results} == {"dead"}
    assert all(r["diff_pct"] == pytest.approx(-98, abs=2) for r in results)


def test_past_sales_score_only_holds_whose_prices_were_due_to_last() -> None:
    # No HOLD_WATCH: prices end 60 minutes after the wallet's buy, 30 minutes after this sale.
    study = _feed(_lane(), [*QUIET, *_flat(1823, 3600), *_other(3600, 12_000)])
    ends = {k: v["end"] for k, v in study.rows[0]["results"].items()}
    assert ends["hold_15m"] == ends["hold_25m"] == "time"
    assert ends["hold_60m"] == ends["guard_120m"] == "not_due"


def test_a_rug_is_not_scored_for_a_hold_that_a_survivor_could_not_finish() -> None:
    study = _feed(
        _lane(), [*QUIET, *_flat(1823, 2000), _price(2000, 0.02, liq=500.0), *_other(2020, 2200)]
    )
    results = study.rows[0]["results"]
    assert results["hold_15m"]["end"] == "rug"
    assert results["hold_60m"] == {
        "end": "not_due",
        "min": pytest.approx(3.3, abs=0.1),
        "diff_pct": None,
        "if_lost_pct": None,
    }


def test_the_guard_sells_when_the_coin_stops_being_quiet() -> None:
    study = _feed(
        _lane(),
        [*QUIET, _event("HOLD_WATCH", 1810), *_flat(1823, 2000), *_flat(2000, 9200, 0.76)],
    )
    results = study.rows[0]["results"]
    assert results["guard_15m"]["end"] == "guard" and results["guard_15m"]["min"] < 5
    assert results["hold_15m"]["end"] == "time"


def test_a_followed_wallet_selling_ends_a_hold_past_the_time_limit() -> None:
    study = _feed(_lane(), [*QUIET, _event("HOLD_WATCH", 1810), _sell(1900), *_flat(1903, 9200)])
    assert {r["end"] for r in study.rows[0]["results"].values()} == {"wallet_sold"}


def test_a_sale_minutes_after_the_buy_is_not_called_flat() -> None:
    study = _feed(_lane(), [_buy(0), *_flat(3, 60), _sell(60), *_flat(63, 80)])
    assert study.live["M1"].row["state"] == "unclear"


def test_a_draining_pool_and_a_moving_price_are_not_quiet() -> None:
    drain = _feed(_lane(), [*QUIET[:-1], _price(1803, 1.0, liq=LIQ * 0.6)])
    assert drain.live["M1"].row["state"] == "flat_draining"
    move = _feed(_lane(), [_buy(0), *_flat(3, 1700), *_flat(1703, 1804, 1.3)])
    assert move.live["M1"].row["state"] == "moving"


def test_holders_are_compared_and_a_repeated_report_says_nothing() -> None:
    before = [{"owner": "A", "pct": 6.0}, {"owner": "B", "pct": 4.0}]
    assert holders_kept(before, [{"owner": "A", "pct": 6.0}]) == pytest.approx(0.6)
    assert holders_kept(before, list(before)) is None
    assert holders_kept([], before) is None


def test_quiet_sales_are_split_by_what_the_top_holders_did() -> None:
    first = [{"owner": "A", "pct": 6.0}, {"owner": "B", "pct": 4.0}]
    later = [{"owner": "A", "pct": 6.0}, {"owner": "B", "pct": 3.9}]
    study = _feed(
        _lane(),
        [
            *QUIET[:2],
            _event("HOLDERS", 10, when="open", holders=first),
            *QUIET[2:],
            _event("HOLD_WATCH", 1810),
            _event("HOLDERS", 1812, when="sale", holders=later),
            *_flat(1823, 9200),
        ],
    )
    assert study.rows[0]["holders_kept"] == pytest.approx(0.99)
    assert "time_stop/flat_steady/holders_holding" in study.summary()["groups"]


def test_the_lane_trades_the_same_with_and_without_the_study() -> None:
    events = [*QUIET, _event("HOLD_WATCH", 1810), *_flat(1823, 9200, 1.5)]
    alone, studied = _lane(), _lane()
    for e in events:
        alone.step(e)
    _feed(studied, events)
    assert studied.summary() == alone.summary()


def test_one_junk_quote_is_neither_a_rug_nor_a_price() -> None:
    # A 30x quote from a $50M pool, on the last tick of the 15-minute hold; normal prices follow.
    junk = _price(2703, 30.0, liq=50_000_000.0)
    study = _feed(
        _lane(), [*QUIET, _event("HOLD_WATCH", 1810), *_flat(1823, 2703), junk, *_flat(2723, 9200)]
    )
    results = study.rows[0]["results"]
    assert {r["end"] for r in results.values()} == {"time"}
    assert abs(results["hold_15m"]["diff_pct"]) < 5


def test_a_coin_barely_priced_or_long_drained_is_not_quiet() -> None:
    silent = _feed(_lane(), [_buy(0), _price(3, 1.0), _price(1803, 1.0)])
    assert silent.live["M1"].row["state"] == "unclear"
    drained = _feed(_lane(), [_buy(0), *_flat(3, 1000), *_flat(1003, 1804, liq=LIQ * 0.15)])
    assert drained.live["M1"].row["state"] == "flat_draining"


def test_a_pool_drained_before_and_after_the_sale_is_a_rug() -> None:
    lane_events = [_buy(0), *_flat(3, 1000), *_flat(1003, 1804, liq=LIQ * 0.15)]
    study = _feed(_lane(), [*lane_events, _event("HOLD_WATCH", 1810), _price(1823, 1.0, liq=8e4)])
    assert {sh.end for sh in study.live["M1"].shadows} == {"rug"}


def test_a_crash_before_the_watch_confirms_still_counts_for_long_holds() -> None:
    crash = _price(1808, 0.02, liq=500.0)
    study = _feed(_lane(), [*QUIET, crash, _event("HOLD_WATCH", 1830), *_other(1840, 2200)])
    assert {r["end"] for r in study.rows[0]["results"].values()} == {"rug"}


def test_past_prices_that_stop_early_are_lost_and_bounded() -> None:
    study = _feed(_lane(), [*QUIET, *_flat(1823, 2000), *_other(2000, 12_000)])
    assert study.rows[0]["results"]["hold_15m"]["end"] == "lost"
    assert study.rows[0]["results"]["hold_15m"]["if_lost_pct"] < -90
    worst = study.summary()["groups"]["time_stop/flat_steady"]["variants"][0]
    assert worst["scored"] == 0 and worst["avg_if_lost_is_zero_pct"] < -90


def test_a_holder_read_long_after_the_sale_is_ignored() -> None:
    study = _feed(_lane(), [*QUIET, _event("HOLDERS", 5000, when="sale", holders=[{"owner": "A"}])])
    assert study.holders == {}


def test_a_buy_snapshot_that_arrives_after_the_sale_is_ignored() -> None:
    study = _feed(_lane(), [*QUIET, _event("HOLDERS", 1812, when="open", holders=[{"owner": "A"}])])
    assert study.holders == {}


def _cli_run(root: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """Two starts of ``meme follow run`` on the same files; returns the last summary."""
    monkeypatch.setattr("trader.cli.meme_follow.configs_root", lambda: ROOT / "configs")
    start = datetime.now(UTC) - timedelta(hours=4)
    shift = start - datetime.fromisoformat(_t(0))
    state = root / "state" / "follow.json"
    state.parent.mkdir(parents=True)
    begin = {"run_start": start.isoformat(), "journaled_until": "", "version": 1}
    state.write_text(json.dumps(begin | {"min_liquidity_from": start.isoformat()}))
    feed = root / "meme" / "watch"
    feed.mkdir(parents=True)
    for e in [*QUIET, *_flat(1823, 9200)]:
        ts = (datetime.fromisoformat(e["ts"]) + shift).isoformat()
        with (feed / f"{ts[:10]}.jsonl").open("a") as fh:
            fh.write(json.dumps({**e, "ts": ts, "pair_created_ms": None}) + "\n")
    cmd = ["meme", "follow", "run", "--config", str(FOLLOW), "--polls", "1", "--poll-s", "0"]
    for _ in range(2):
        out = CliRunner().invoke(app, cmd)
        assert out.exit_code == 0, out.output
    return json.loads((root / "state" / "follow-summary.json").read_text())


def test_a_restart_rebuilds_the_study_without_repeating_rows(
    _isolated_data: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    summary = _cli_run(_isolated_data, monkeypatch)
    assert summary["closed_trades"] == 1 and summary["hold_study"]["sales"] == 1
    lines = (_isolated_data / "logs" / "follow-hold-study.jsonl").read_text().splitlines()
    assert len(lines) == 1


@pytest.mark.parametrize("part", ["on_event", "summary", "__post_init__"])
def test_a_fault_in_the_study_does_not_stop_the_lane(
    part: str, _isolated_data: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def _boom(*_: Any) -> None:
        raise KeyError("study bug")

    monkeypatch.setattr(HoldStudy, part, _boom)
    summary = _cli_run(_isolated_data, monkeypatch)
    assert summary["closed_trades"] == 1 and summary["hold_study"] is None


def test_the_watch_prices_sold_coins_on_top_of_its_cap_and_reads_holders_once(
    tmp_path: Path,
) -> None:
    state = WatchState(load_watch_settings(WATCH))
    state.recent = {f"R{i}": _t(i) for i in range(100)}
    path = tmp_path / "s.json"
    path.write_text(json.dumps({"open": [{"mint": "O"}], "hold_study": {"watching": ["H"]}}))
    state.load_open(path)
    coins = state.coins_to_price(_t(120))
    assert coins[0] == "O" and coins[-1] == "H"
    assert len(coins) == state.s.max_priced_coins + 1
    assert state.new_snapshots() == [("O", "open"), ("H", "sale")]
    assert state.new_snapshots() == []


def test_the_watch_records_holders_and_survives_a_failed_read(tmp_path: Path) -> None:
    class _Sources:
        def safety(self, mint: str) -> dict[str, Any]:
            if mint == "BAD":
                raise IncompleteRead(b"")
            return {"top_holders": [{"owner": "A", "pct": 5.0, "insider": False}]}

    async def _go() -> WatchLoop:
        loop = WatchLoop(
            load_watch_settings(WATCH),
            tmp_path / "f.json",
            tmp_path / "w.json",
            EventLog(tmp_path / "watch"),
            _Sources(),  # type: ignore[arg-type]
            lambda _: None,
        )
        loop.to_snap.put_nowait(("BAD", "open"))
        loop.to_snap.put_nowait(("M1", "sale"))
        task = asyncio.create_task(loop._holders())
        while not loop.state.counts.get("holder_reads"):
            await asyncio.sleep(0.01)
        task.cancel()
        return loop

    loop = asyncio.run(asyncio.wait_for(_go(), 5))
    assert loop.state.counts == {"holder_reads_failed": 1, "holder_reads": 1}
    row = json.loads(next((tmp_path / "watch").glob("*.jsonl")).read_text())
    assert (row["type"], row["mint"], row["when"]) == ("HOLDERS", "M1", "sale")
