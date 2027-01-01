"""ADR-093: the wallet-follow lane skips coins whose pool is too small."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from pydantic import ValidationError
from typer.testing import CliRunner

from trader.cli.main import app
from trader.meme.follow import FollowFilters, FollowLane, load_follow_params

from .test_meme_follow import FOLLOW, _buy, _price, _run, _t

CMD = ["meme", "follow", "run", "--config", str(FOLLOW), "--polls", "1", "--poll-s", "0"]


def _lane(since: str | None = None) -> FollowLane:
    return FollowLane(load_follow_params(FOLLOW), min_liquidity_from=since)


def test_a_small_pool_is_skipped_and_journaled() -> None:
    lane = _lane()
    rows = _run(lane, [_buy(0), _price(3, 1.0, liq=15_999.0)])
    assert [(r["type"], r["reason"]) for r in rows] == [("SKIPPED", "small_pool")]
    assert lane.positions == {} and lane.cash == 10_000


def test_a_pool_at_the_floor_is_bought_with_its_stop() -> None:
    lane = _lane()
    rows = _run(lane, [_buy(0), _price(3, 1.0, liq=16_000.0)])
    assert rows[0]["type"] == "OPENED"
    pos = lane.positions["M1"]
    assert pos.stop_price == pytest.approx(pos.entry_price * 0.7)


def test_buys_before_the_floor_started_replay_unchanged() -> None:
    lane = _lane(since=_t(100))
    _run(lane, [_buy(0), _price(3, 1.0, liq=9_000.0)])
    assert list(lane.positions) == ["M1"]
    rows = _run(lane, [_buy(101, "M2"), _price(104, 1.0, "M2", liq=9_000.0)])
    assert rows[0]["reason"] == "small_pool" and list(lane.positions) == ["M1"]


def test_an_open_position_is_still_managed_when_its_pool_shrinks_below_the_floor() -> None:
    lane = _lane()
    _run(lane, [_buy(0), _price(3, 1.0, liq=20_000.0), _price(20, 1.0, liq=12_000.0)])
    assert list(lane.positions) == ["M1"]
    assert _run(lane, [_price(40, 0.5, liq=12_000.0)])[0]["reason"] == "stop"


def test_a_negative_floor_is_refused() -> None:
    raw = load_follow_params(FOLLOW).filters.model_dump()
    with pytest.raises(ValidationError):
        FollowFilters.model_validate(raw | {"min_liquidity_usd": -1})


def test_a_restart_keeps_the_run_and_a_position_in_a_small_pool(_isolated_data: Path) -> None:
    start = datetime.now(UTC) - timedelta(minutes=5)

    def at(seconds: float) -> str:
        return (start + timedelta(seconds=seconds)).isoformat()

    state = _isolated_data / "state" / "follow.json"
    state.parent.mkdir(parents=True)
    run = {"run_start": at(-60), "journaled_until": at(3), "version": 1}
    state.write_text(json.dumps(run))
    feed = _isolated_data / "meme" / "watch"
    feed.mkdir(parents=True)
    price = {**_price(3, 1.0, liq=9_000.0), "ts": at(3), "pair_created_ms": None}
    rows = [{**_buy(0), "ts": at(0)}, price]
    (feed / f"{at(0)[:10]}.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))

    starts = []
    for _ in range(2):  # the second restart must not move the floor's start
        r = CliRunner().invoke(app, CMD)
        assert r.exit_code == 0, r.output
        saved = json.loads(state.read_text())
        starts.append(saved.pop("min_liquidity_from"))
        assert saved.pop("unpriced_from")  # the start of a later rule (ADR-098)
        assert saved.pop("adaptive_hold_from")  # and of the next one (ADR-100)
        assert saved.pop("jump_pool_from")  # and of the one after (ADR-111)
        assert saved == run
        summary = json.loads((state.parent / "follow-summary.json").read_text())
        assert [p["mint"] for p in summary["open"]] == ["M1"]
    assert starts[0] == starts[1] > at(3)
    assert not (_isolated_data / "archive").exists()


def test_a_new_run_starts_with_the_floor_on(_isolated_data: Path) -> None:
    (_isolated_data / "meme" / "watch").mkdir(parents=True)
    assert CliRunner().invoke(app, CMD).exit_code == 0
    state = json.loads((_isolated_data / "state" / "follow.json").read_text())
    assert state["min_liquidity_from"] == state["run_start"]
