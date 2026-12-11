"""`perps paper close-all`: close a stopped account's trades at its saved marks (ADR-063)."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from decimal import Decimal as D
from pathlib import Path

import pytest

from tests.perps_support import fixture_params
from trader.perps.account_state import dump_account
from trader.perps.close_all import CloseAllError, close_all
from trader.perps.math import PerpSide
from trader.perps.simulator import PaperPerpsAccount

T0 = datetime(2026, 12, 1, tzinfo=UTC)
NOW = datetime(2026, 12, 11, 9, 30, tzinfo=UTC)


def _run(tmp_path: Path, marks: dict[str, str]) -> tuple[Path, Path]:
    a = PaperPerpsAccount.start(fixture_params(), T0)
    assert a.open("SOL", PerpSide.LONG, {"SOL": D(100), "ETH": D(2000)}, T0).approved
    assert a.open("ETH", PerpSide.SHORT, {"SOL": D(100), "ETH": D(2000)}, T0).approved
    a.events = []
    state = tmp_path / "state.json"
    state.write_text(
        json.dumps({"state_version": 1, "meta": {"marks": marks}, "account": dump_account(a)})
    )
    return state, tmp_path / "events.jsonl"


def test_closes_every_position_at_the_saved_marks(tmp_path: Path) -> None:
    state, events = _run(tmp_path, {"SOL": "110", "ETH": "1900"})
    out = close_all(fixture_params(), state, events, "owner retired it", NOW)
    assert [(e["market"], e["exit"]) for e in out] == [("ETH", "1900"), ("SOL", "110")]
    assert all(e["reason"] == "OWNER_CLOSED: owner retired it" for e in out)
    assert all(D(e["pnl_usd"]) > 0 for e in out)  # long up 10%, short down 5%
    saved = json.loads(state.read_text())
    assert saved["account"]["positions"] == {} and saved["meta"]["marks"]["SOL"] == "110"
    assert len(events.read_text().splitlines()) == 2


def test_nothing_open_writes_nothing(tmp_path: Path) -> None:
    state, events = _run(tmp_path, {"SOL": "110", "ETH": "1900"})
    close_all(fixture_params(), state, events, "first", NOW)
    before = state.read_text()
    assert close_all(fixture_params(), state, events, "again", NOW) == []
    assert state.read_text() == before and len(events.read_text().splitlines()) == 2


def test_a_coin_without_a_saved_price_closes_nothing(tmp_path: Path) -> None:
    state, events = _run(tmp_path, {"SOL": "110"})
    before = state.read_text()
    with pytest.raises(CloseAllError, match="no saved price for ETH"):
        close_all(fixture_params(), state, events, "retire", NOW)
    assert state.read_text() == before and not events.exists()


def test_missing_run_or_reason_fails(tmp_path: Path) -> None:
    with pytest.raises(CloseAllError, match="no saved run"):
        close_all(fixture_params(), tmp_path / "x.json", tmp_path / "e", "r", NOW)
    state, events = _run(tmp_path, {"SOL": "1", "ETH": "1"})
    with pytest.raises(CloseAllError, match="reason"):
        close_all(fixture_params(), state, events, "  ", NOW)
