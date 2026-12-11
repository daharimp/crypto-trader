"""A failed free review is tried again on a later pass (ADR-058). No network: posts are faked."""

from __future__ import annotations

import json
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from tests.conftest import SHIPPED_CONFIGS
from tests.unit.test_free_trade_review import FakePost
from tests.unit.test_review_every_trade import ANALYSIS, NEW_ID, NOW, data  # noqa: F401
from trader.assistant import free_review as fr
from trader.perps import review_agents as ra

KEY = f"spot/{NEW_ID}"
GOOD = json.dumps(ANALYSIS.model_dump())


def _cfg(**over: Any) -> ra.FreeTradeReviews:
    # Reason: single reviews keep the request counts small and easy to follow.
    base = ra.load_assistant_settings(SHIPPED_CONFIGS).free_trade_reviews
    return base.model_copy(update={"debate": False, **over})


def _facts(t: dict[str, Any]) -> dict[str, Any]:
    return {"trade": t, "measured": {}, "candles": {"timeframe": "4h", "rows": []}}


def _saved(data_root: Path) -> dict[str, Any]:
    (js,) = (data_root / "reports" / "trades" / "spot").glob("*.json")
    return json.loads(js.read_text())


def _pass(cur: dict[str, Any], post: FakePost, data_root: Path, at: Any, **over: Any) -> int:
    sent: list[str] = []
    n = fr.run_pass(
        cur, fr.FreeReviewer("k", _cfg(**over), post), data_root, ["spot"], at, _facts, sent.append
    )
    cur["_sent"] = sent
    return n


def test_shipped_settings_retry_three_times_ninety_minutes_apart() -> None:
    cfg = _cfg()
    assert cfg.max_attempts == 3 and cfg.retry_after_minutes == 90
    assert ra.FreeTradeReviews().max_attempts == 1  # older files keep one attempt


def test_failed_review_is_retried_after_the_wait_and_then_saved(data: Path) -> None:  # noqa: F811
    cur: dict[str, Any] = {"free_done": [], "free_calls": {}}
    assert _pass(cur, FakePost(OSError("400"), OSError("400")), data, NOW) == 1
    assert _saved(data)["skipped"] and KEY not in cur["free_done"]
    assert cur["free_failed"][KEY]["attempts"] == 1
    assert "retry 2 of 3 in 90 min" in cur["_sent"][0]
    # Too early: the skip report exists and the wait is not over, so nothing is asked.
    post = FakePost()
    assert _pass(cur, post, data, NOW + timedelta(minutes=30)) == 0 and post.calls == []
    # After the wait the trade is reviewed again and the report is replaced.
    assert _pass(cur, FakePost(GOOD), data, NOW + timedelta(minutes=91)) == 1
    saved = _saved(data)
    assert saved["skipped"] is None and saved["reviewer"] == "m/free-a:free"
    assert KEY in cur["free_done"] and cur["free_failed"] == {}
    assert "review skipped" not in cur["_sent"][0]


def test_retries_stop_after_the_last_attempt(data: Path) -> None:  # noqa: F811
    cur: dict[str, Any] = {"free_done": [], "free_calls": {}}
    at = NOW
    for _ in range(3):
        assert _pass(cur, FakePost(OSError("504"), OSError("504")), data, at) == 1
        at += timedelta(minutes=90)
    assert KEY in cur["free_done"] and cur["free_failed"] == {}
    assert "retry" not in cur["_sent"][0]  # the last failure promises nothing more
    post = FakePost()
    assert _pass(cur, post, data, at + timedelta(hours=3)) == 0 and post.calls == []
    # 3 attempts x 2 requests each; failed requests count toward the day's budget
    assert sum(cur["free_calls"].values()) == 6


def test_one_attempt_keeps_the_old_behaviour(data: Path) -> None:  # noqa: F811
    cur: dict[str, Any] = {"free_done": [], "free_calls": {}}
    assert _pass(cur, FakePost(OSError("400"), OSError("400")), data, NOW, max_attempts=1) == 1
    assert KEY in cur["free_done"] and cur["free_failed"] == {}
    assert "retry" not in cur["_sent"][0]


def test_retry_due_and_bad_settings() -> None:
    cfg = _cfg()
    failed = {
        "a": {"attempts": 1, "last_utc": (NOW - timedelta(minutes=95)).isoformat()},
        "b": {"attempts": 1, "last_utc": (NOW - timedelta(minutes=10)).isoformat()},
        "c": {"attempts": 3, "last_utc": (NOW - timedelta(days=1)).isoformat()},
    }
    assert fr.retry_due(failed, NOW, cfg) == {"a"}
    with pytest.raises(ValueError):
        ra.FreeTradeReviews(max_attempts=0)
    with pytest.raises(ValueError):
        ra.FreeTradeReviews(retry_after_minutes=5)
