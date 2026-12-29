"""ADR-105: AI decisions and trades carry the code version and a hash of the AI setup."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.perps_support import fixture_params
from tests.unit.test_perps_settings_change import Feed
from trader.perps import ai_decisions, version_stamp
from trader.perps.ai_decisions import AiTradeDecisions
from trader.perps.history import read_history
from trader.perps.review_agents import load_assistant_settings
from trader.perps.session import PerpsSession
from trader.perps.trade_log import perps_trades

ROOT = Path(__file__).resolve().parents[2]


def _run(tmp: Path, stamp: dict[str, str]) -> list[dict[str, object]]:
    feed = Feed()
    s = PerpsSession(fixture_params(), feed, tmp / "s.json", tmp / "e.jsonl", stamp=stamp)
    s.cycle(feed.now())
    s.cycle(feed.step())
    return [json.loads(line) for line in (tmp / "e.jsonl").read_text().splitlines()]


def test_trades_are_stamped_and_other_events_are_not(tmp_path: Path) -> None:
    label = {"code_version": "abc1234", "ai_version": "f00"}
    events = _run(tmp_path, label)
    opened = [e for e in events if e["event"] == "OPENED"]
    assert opened and all(label.items() <= e.items() for e in opened)
    assert all("code_version" not in e for e in events if e["event"] == "ACCOUNT_STARTED")
    # Labels stay out of the saved state, so an older version can still load it.
    assert "code_version" not in (tmp_path / "s.json").read_text()


def test_ai_decisions_and_closes_are_stamped_when_written(tmp_path: Path) -> None:
    feed, label = Feed(), {"code_version": "abc1234", "ai_version": "f00"}
    s = PerpsSession(fixture_params(), feed, tmp_path / "s.json", tmp_path / "e.jsonl", stamp=label)
    s.cycle(feed.now())
    assert s.acct is not None
    for kind in ("AI_DECISION", "CLOSED", "LIQUIDATED", "DAY_ROLLED"):
        s.acct._log(feed.now(), kind, market="SOL")
    stamped = {e["event"]: label.items() <= e.items() for e in s._flush_events()}
    assert stamped == {"AI_DECISION": True, "CLOSED": True, "LIQUIDATED": True, "DAY_ROLLED": False}


def test_readers_take_stamped_and_old_events_alike(tmp_path: Path) -> None:
    events = [
        {"event": "OPENED", "at_utc": "2026-12-01T00:00:00+00:00", "market": "SOL",
         "side": "short", "entry": "100", "size_usd": "100", "collateral_usd": "10",
         "fee_usd": "0", "stop_price": "110", "liquidation_price": "150", "leverage": "2"},
        {"event": "CLOSED", "at_utc": "2026-12-01T04:00:00+00:00", "market": "SOL",
         "side": "short", "exit": "90", "pnl_usd": "10", "fees_usd": "0", "reason": "X"},
    ]  # fmt: skip
    new = [{**e, "code_version": "abc1234", "ai_version": "f00"} for e in events]
    assert perps_trades(new, "a") == perps_trades(events, "a") != []
    read = []
    for rows in (events, new):
        p = tmp_path / f"{len(read)}.jsonl"
        p.write_text("".join(json.dumps(e) + "\n" for e in rows))
        read.append(read_history(p)["trades"])
    assert read[0] == read[1] != []


def test_the_hash_is_stable_and_follows_prompts_and_settings(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cfg = load_assistant_settings(ROOT / "configs").ai_trade_decisions
    first = version_stamp.ai_version(cfg)
    assert first == version_stamp.ai_version(cfg.model_copy(deep=True)) and len(first) == 10
    assert version_stamp.ai_version(cfg.model_copy(update={"models": ["other"]})) != first
    monkeypatch.setattr(ai_decisions, "SYSTEM", ai_decisions.SYSTEM + " ")
    assert version_stamp.ai_version(cfg) != first


def test_missing_versions_fall_back_and_never_raise(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("TRADER_COMMIT", raising=False)
    assert version_stamp.stamp(None) == {"code_version": "unknown", "ai_version": "none"}
    monkeypatch.setenv("TRADER_COMMIT", " abc1234\n")
    assert version_stamp.code_version() == "abc1234"

    def broken(_cfg: AiTradeDecisions) -> str:
        raise RuntimeError("no")

    monkeypatch.setattr(version_stamp, "ai_version", broken)
    assert version_stamp.stamp(AiTradeDecisions())["ai_version"] == "unknown"
