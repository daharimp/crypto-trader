"""One-tap trade approval (ADR-088): proposals, taps, expiry, confidence threshold. Offline."""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from tests.conftest import SHIPPED_CONFIGS
from tests.unit.test_perps_session import DOWN, Feed, _session
from trader.perps import approvals as ap
from trader.perps.ai_decisions import AiCall
from trader.perps.approval_gate import Gate, _end_steer, ai_reasons, mid_bar_opens
from trader.perps.math import PerpSide
from trader.session.alerts import Alerter

H4 = timedelta(hours=4)
SETTINGS = ap.ApprovalSettings(
    wait_minutes=20, auto_take_min_confidence=70, max_drift_r=Decimal("0.5")
)


def _gated(tmp_path: Path, feed: Feed) -> tuple[Any, list[str], list[tuple[Any, str]]]:
    s, sent = _session(tmp_path, feed)
    s.approval = Gate(SETTINGS, ap.ApprovalStore(tmp_path / "approvals", "main-hybrid"), H4)
    rich: list[tuple[Any, str]] = []
    s.approval_notify = lambda p, text: rich.append((p, text))
    s.account = "main-hybrid"
    return s, sent, rich


def _pending(tmp_path: Path) -> list[ap.Proposal]:
    return ap.ApprovalStore(tmp_path / "approvals", "main-hybrid").load()[0]


def test_new_entries_become_proposals_not_orders(tmp_path: Path) -> None:
    feed = Feed(DOWN)
    s, sent, rich = _gated(tmp_path, feed)
    events = s.cycle(feed.now())
    assert s.acct is not None and s.acct.positions == {}
    kinds = [e["event"] for e in events]
    assert kinds.count("APPROVAL_PROPOSED") == 2 and "OPENED" not in kinds
    pending = _pending(tmp_path)
    assert {p.market for p in pending} == {"SOL", "ETH"}
    p = pending[0]
    assert (
        p.side == "short" and p.stop_price is not None and Decimal(p.stop_price) > Decimal(p.price)
    )  # a short's stop is above the entry: every proposal carries one
    assert p.collateral_usd and p.leverage and p.token
    assert len(rich) == 2 and rich[0][1].startswith("SHORT")
    # The token never goes into the event log.
    assert all("token" not in e for e in events)
    assert sent == []  # Reason: proposals go through the rich sender only


def test_take_opens_at_the_price_then_and_skip_drops(tmp_path: Path) -> None:
    feed = Feed(DOWN)
    s, sent, _ = _gated(tmp_path, feed)
    s.cycle(feed.now())
    by = {p.market: p for p in _pending(tmp_path)}
    root = tmp_path / "approvals"
    assert ap.write_answer(root, "main-hybrid", by["SOL"].id, by["SOL"].token, "take")
    assert ap.write_answer(root, "main-hybrid", by["ETH"].id, by["ETH"].token, "skip")
    done = s.tend(feed.now() + timedelta(minutes=1))
    assert {p.market: p.outcome for p in done} == {"SOL": "taken", "ETH": "skipped"}
    assert s.acct is not None and set(s.acct.positions) == {"SOL"}
    assert s.acct.positions["SOL"].side == PerpSide.SHORT
    assert _pending(tmp_path) == []
    assert any(t.startswith("opened short SOL") for t in sent)
    recent = ap.ApprovalStore(root, "main-hybrid").load()[1]
    assert {p.outcome for p in recent} == {"taken", "skipped"}
    # The saved session has the position (a restart keeps it).
    saved = json.loads(s.state_path.read_text())
    assert "SOL" in json.dumps(saved["account"])


def test_a_wrong_token_or_unknown_id_is_not_a_tap(tmp_path: Path) -> None:
    feed = Feed(DOWN)
    s, _, _ = _gated(tmp_path, feed)
    s.cycle(feed.now())
    p = _pending(tmp_path)[0]
    root = tmp_path / "approvals"
    assert not ap.write_answer(root, "main-hybrid", p.id, "nope", "take")
    assert not ap.write_answer(root, "main-hybrid", "x-1", p.token, "take")
    assert not ap.write_answer(root, "main-hybrid", p.id, p.token, "double")
    # A forged answer file with the wrong token is ignored by the bot too.
    answers = root / "answers" / "main-hybrid"
    answers.mkdir(parents=True)
    (answers / f"{p.id}.json").write_text(json.dumps({"action": "take", "token": "forged"}))
    assert s.tend(feed.now() + timedelta(minutes=1)) == []


CASES = [
    (80, 70, "auto_taken"),
    (60, 70, "auto_skipped"),
    (None, 0, "auto_skipped"),
    (100, 101, "auto_skipped"),
]


@pytest.mark.parametrize(("conf", "threshold", "outcome"), CASES)
def test_unanswered_goes_ahead_only_at_or_above_the_threshold(
    conf: int | None, threshold: int, outcome: str
) -> None:
    p = _proposal(confidence=conf)
    end = _end(p)
    assert ap.due_outcome(p, None, end - timedelta(seconds=1), Decimal(100), SETTINGS, 70) is None
    assert ap.due_outcome(p, None, end, Decimal(100), SETTINGS, threshold) == outcome


def test_price_running_off_drops_it_even_after_take() -> None:
    p = _proposal(confidence=99)  # entry 100, stop 110: R = 10
    t = _end(p) - timedelta(minutes=5)
    assert ap.due_outcome(p, "take", t, Decimal("104.9"), SETTINGS, 70) == "taken"
    assert ap.due_outcome(p, "take", t, Decimal("94"), SETTINGS, 70) == "drifted"
    assert ap.due_outcome(p, "skip", t, Decimal("94"), SETTINGS, 70) == "skipped"
    assert ap.due_outcome(p, "take", t, None, SETTINGS, 70) is None  # never fills blind
    assert ap.due_outcome(p, "take", _end(p), None, SETTINGS, 70) == "stale"


def test_auto_take_opens_and_a_new_bar_expires_leftovers(tmp_path: Path) -> None:
    feed = Feed(DOWN)
    s, _, _ = _gated(tmp_path, feed)
    s.cycle(feed.now())
    # Setup-score fallback is absent on the fixture account, so nothing auto-takes.
    done = s.tend(feed.now() + timedelta(minutes=25))
    assert {p.outcome for p in done} == {"auto_skipped"} and s.acct is not None
    assert s.acct.positions == {}
    # A proposal left over when the next bar closes is dropped as stale.
    s.cycle(feed.now() + timedelta(minutes=30))  # same bar: nothing new
    feed.closes.append(feed.closes[-1] * 0.99)
    s.approval.store.save(  # type: ignore[union-attr]
        [_proposal(bar_close=s.meta["last_bar"])], [], SETTINGS
    )
    events = s.cycle(feed.now())
    assert any(e["event"] == "APPROVAL_DECIDED" and e["outcome"] == "stale" for e in events)


def test_threshold_from_the_page_overrides_the_config(tmp_path: Path) -> None:
    root = tmp_path / "approvals"
    store = ap.ApprovalStore(root, "main-hybrid")
    assert not ap.write_threshold(root, "main-hybrid", 50)  # approval not on yet
    store.save([], [], SETTINGS)
    assert store.threshold(SETTINGS) == 70
    assert ap.write_threshold(root, "main-hybrid", 55)
    assert store.threshold(SETTINGS) == 55
    assert not ap.write_threshold(root, "main-hybrid", 150)
    store.settings_path.write_text(json.dumps({"auto_take_min_confidence": -3}))
    assert store.threshold(SETTINGS) == 70  # a damaged value never turns auto-take on


def test_settings_load_and_fail_closed(tmp_path: Path) -> None:
    f = tmp_path / "approvals.yaml"
    assert ap.load_settings(f, "main-hybrid") is None
    f.write_text("accounts:\n  main-hybrid: {wait_minutes: 20, auto_take_min_confidence: 70, "
                 "max_drift_r: 0.5}\n")  # fmt: skip
    assert ap.load_settings(f, "main-hybrid") == SETTINGS
    assert ap.load_settings(f, "main") is None
    f.write_text("accounts:\n  main-hybrid: {wait_minutes: 300, auto_take_min_confidence: 70, "
                 "max_drift_r: 0.5}\n")  # fmt: skip
    with pytest.raises(ValueError):
        ap.load_settings(f, "main-hybrid")
    f.write_text("accounts:\n  main-hybrid: {wait_minutes: 20}\n")
    with pytest.raises(ValueError):
        ap.load_settings(f, "main-hybrid")


def test_shipped_config_lists_only_the_hybrid_copy() -> None:
    path = SHIPPED_CONFIGS / "approvals.yaml"
    assert ap.load_settings(path, "main-hybrid") is not None
    for other in ("main", "degen", "main-rules", "main-500"):
        assert ap.load_settings(path, other) is None


def test_ai_confidence_is_read_leniently_and_reaches_the_rundown() -> None:
    assert AiCall(market="SOL", action="hold", confidence=72.4).confidence == 72  # type: ignore[arg-type]
    assert AiCall(market="SOL", action="hold", confidence=140).confidence is None
    assert AiCall(market="SOL", action="hold", confidence="high").confidence is None  # type: ignore[arg-type]
    why = ai_reasons(
        [
            {"event": "AI_DECISION", "market": "SOL", "action": "hold", "side": "short",
             "confidence": 81, "reason": "clean breakdown"},
            {"event": "AI_DECISION", "market": "ETH", "action": "open", "open_side": "long",
             "confidence": 90, "refused": "setup not ok"},
            {"event": "AI_DECISION", "market": "BTC", "action": "open", "open_side": "long",
             "side": "long", "confidence": 66},
        ]
    )  # fmt: skip
    assert why[("SOL", "short")].confidence == 81 and ("SOL", "long") not in why
    assert ("ETH", "long") not in why and why[("BTC", "long")].confidence == 66
    text = ap.rundown(_proposal(confidence=81, reason="clean breakdown"), 70)
    assert "Confidence 81/100" in text and "goes ahead" in text and text.isascii()


def test_ntfy_carries_take_and_skip_buttons() -> None:
    reqs: list[Any] = []
    a = Alerter("https://ntfy.example/topic", "ntfy", "[x]", post=reqs.append)
    url = "https://box.ts.net/approve/api/answer?account=main-hybrid&id=a&token=t&action=take"
    assert a.send("body", title="Approve short SOL?", actions=[("http", "Take, now;", url)])
    headers = {k.lower(): v for k, v in reqs[0].header_items()}
    assert headers["title"] == "Approve short SOL?"
    assert headers["actions"] == f"http, Take  now , {url}, clear=true"


def test_a_trade_opened_mid_bar_is_marked_from_its_fill_only(tmp_path: Path) -> None:
    feed = Feed(DOWN)
    s, _, _ = _gated(tmp_path, feed)
    s.cycle(feed.now())
    p = next(q for q in _pending(tmp_path) if q.market == "SOL")
    ap.write_answer(tmp_path / "approvals", "main-hybrid", p.id, p.token, "take")
    s.tend(feed.now() + timedelta(minutes=10))
    assert s.acct is not None and "SOL" in s.acct.positions
    # The forming bar spikes far above the short's stop before the fill, then settles.
    feed.closes.append(feed.closes[-1] * 0.995)
    rows = feed(None, None)  # type: ignore[arg-type]
    rows[-2][2] = rows[-2][4] * 3  # huge high inside the bar the tap opened in
    feed.rows = rows
    s.cycle(feed.now())
    assert "SOL" in s.acct.positions  # not stopped by a spike from before its fill
    assert mid_bar_opens(s.meta, datetime.fromisoformat(s.meta["last_bar"]) + H4) == set()


def test_an_ai_open_that_does_not_happen_restores_the_days_wait(tmp_path: Path) -> None:
    feed = Feed(DOWN)
    s, _, _ = _gated(tmp_path, feed)
    s.cycle(feed.now())
    assert s.acct is not None
    p = _proposal(source="ai_open", outcome="skipped")
    s.meta["ai_steer"] = {"SOL": {"side": "short", "opened": False}}
    _end_steer(s.acct, s.meta, p, feed.now())
    assert "SOL" in s.acct.stopped_today and "ai_steer" not in s.meta


def test_no_fill_once_the_next_bar_has_closed_and_wait_must_fit_a_bar(tmp_path: Path) -> None:
    feed = Feed(DOWN)
    s, _, _ = _gated(tmp_path, feed)
    s.cycle(feed.now())
    p = _pending(tmp_path)[0]
    ap.write_answer(tmp_path / "approvals", "main-hybrid", p.id, p.token, "take")
    late = datetime.fromisoformat(p.bar_close) + H4
    done = s.tend(late)
    assert done and all(q.outcome == "stale" for q in done if q.id == p.id)
    assert s.acct is not None and p.market not in s.acct.positions
    with pytest.raises(ValueError):
        Gate(SETTINGS, ap.ApprovalStore(tmp_path, "x"), timedelta(minutes=15))


def test_once_runs_make_no_proposals(tmp_path: Path) -> None:
    feed = Feed(DOWN)
    s, _, rich = _gated(tmp_path, feed)
    s.once = True
    events = s.cycle(feed.now())
    assert not any(e["event"] == "APPROVAL_PROPOSED" for e in events) and rich == []
    assert s.acct is not None and s.acct.positions == {}


def _proposal(**kw: Any) -> ap.Proposal:
    base: dict[str, Any] = {
        "id": "20260101T000000-SOL-abcd",
        "account": "main-hybrid",
        "market": "SOL",
        "side": "short",
        "created_at": "2026-01-01T00:00:00+00:00",
        "expires_at": "2026-01-01T00:20:00+00:00",
        "bar_close": "2026-01-01T00:00:00+00:00",
        "price": "100",
        "token": "tok",
        "stop_price": "110",
    }
    base.update(kw)
    return ap.Proposal(**base)


def _end(p: ap.Proposal) -> Any:
    from datetime import datetime

    return datetime.fromisoformat(p.expires_at)


def test_unwritable_approval_files_skip_the_entry_but_the_cycle_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 2026-12-17: Docker created data/approvals as root; every main-hybrid cycle then failed.
    feed = Feed(DOWN)
    s, sent, rich = _gated(tmp_path, feed)

    def denied(*a: Any, **k: Any) -> None:
        raise PermissionError("Permission denied: 'main-hybrid.tmp'")

    monkeypatch.setattr(ap.ApprovalStore, "save", denied)
    events = s.cycle(feed.now())
    kinds = [e["event"] for e in events]
    assert "APPROVAL_FAILED" in kinds and "APPROVAL_PROPOSED" not in kinds
    assert s.acct is not None and s.acct.positions == {}  # fail closed: no trade
    assert s.state_path.exists()  # the account itself still saved its cycle
    assert rich == [] and any("not writable" in t for t in sent)


def test_wait_is_adjustable_and_kept_under_a_bar(tmp_path: Path) -> None:
    root = tmp_path / "approvals"
    store = ap.ApprovalStore(root, "main-hybrid")
    assert not ap.write_wait(root, "main-hybrid", 5)  # approval not on yet
    store.save([], [], SETTINGS)
    assert ap.write_threshold(root, "main-hybrid", 60)
    assert ap.write_wait(root, "main-hybrid", 0) and store.wait(SETTINGS) == 0
    assert store.threshold(SETTINGS) == 60  # one setting never wipes the other
    assert not ap.write_wait(root, "main-hybrid", ap.MAX_WAIT + 1)
    assert ap.write_wait(root, "main-hybrid", 240)
    assert Gate(SETTINGS, store, timedelta(hours=1)).wait_minutes() == 59
    assert Gate(SETTINGS, store, H4).wait_minutes() == 239


@pytest.mark.parametrize(("conf", "opened"), [(80, True), (50, False)])
def test_no_wait_decides_at_once_by_confidence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, conf: int, opened: bool
) -> None:
    from trader.perps import session as sess
    from trader.perps.approval_gate import Why

    monkeypatch.setattr(sess, "ai_reasons", lambda ev: {("SOL", "short"): Why(conf, "x")})
    feed = Feed(DOWN)
    s, sent, rich = _gated(tmp_path, feed)
    s.approval.store.save([], [], SETTINGS)  # type: ignore[union-attr]
    ap.write_wait(tmp_path / "approvals", "main-hybrid", 0)
    s.cycle(feed.now())
    assert rich == []  # nothing to tap
    assert _pending(tmp_path) == []
    assert s.acct is not None and ("SOL" in s.acct.positions) is opened
    assert "ETH" not in s.acct.positions  # no confidence: skipped
    verdict = "OPENED" if opened else "SKIPPED"
    assert any(f"-> {verdict}" in t for t in sent)


def test_a_no_wait_trade_is_stopped_by_a_wick_in_its_first_bar(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from trader.perps import session as sess
    from trader.perps.approval_gate import Why

    monkeypatch.setattr(sess, "ai_reasons", lambda ev: {("SOL", "short"): Why(80, "x")})
    feed = Feed(DOWN)
    s, _, _ = _gated(tmp_path, feed)
    s.approval.store.save([], [], SETTINGS)  # type: ignore[union-attr]
    ap.write_wait(tmp_path / "approvals", "main-hybrid", 0)
    s.cycle(feed.now())
    assert s.acct is not None and "SOL" in s.acct.positions
    assert "SOL" in s.meta["entry_setup"]  # recorded on its own bar, as a normal open is
    assert "approval_opened" not in s.meta
    feed.closes.append(feed.closes[-1] * 0.995)
    rows = feed(None, None)  # type: ignore[arg-type]
    rows[-2][2] = rows[-2][4] * 3  # a spike far above the short's stop, then it settles
    feed.rows = rows
    events = s.cycle(feed.now())
    closed = [e for e in events if e["event"] == "CLOSED" and e["market"] == "SOL"]
    assert len(closed) == 1 and closed[0]["reason"] == "STOP_LOSS"


def test_no_wait_respects_the_kill_switch(tmp_path: Path) -> None:
    from trader.perps import approval_gate as ag

    feed = Feed(DOWN)
    s, _, _ = _gated(tmp_path, feed)
    s.cycle(feed.now())
    assert s.acct is not None and s.approval is not None
    prices = {p.market: Decimal(p.price) for p in _pending(tmp_path)}
    pend = [p for p in _pending(tmp_path) if p.market == "SOL"]
    pend[0].confidence, pend[0].expires_at = 90, feed.now().isoformat()
    s.approval.store.save(pend, [], SETTINGS)
    s.approval.made = list(pend)
    s.acct.halted = True
    ag.decide_now(s.approval, s.acct, s.meta, prices, feed.now())
    assert [p.outcome for p in s.approval.decided] == ["refused"]
    assert s.acct.positions == {}


@pytest.mark.parametrize("raw", ["-5", "9999", "0.9", "true", "null", "1e999", '"0"', "[0]"])
def test_a_damaged_wait_falls_back_to_the_config(tmp_path: Path, raw: str) -> None:
    store = ap.ApprovalStore(tmp_path, "main-hybrid")
    store.settings_path.parent.mkdir(parents=True)
    store.settings_path.write_text(f'{{"wait_minutes": {raw}}}')
    assert store.wait(SETTINGS) == 20


def test_two_settings_written_together_are_both_kept(tmp_path: Path) -> None:
    from concurrent.futures import ThreadPoolExecutor

    store = ap.ApprovalStore(tmp_path, "main-hybrid")
    store.save([], [], SETTINGS)
    with ThreadPoolExecutor(2) as pool:
        for n in range(1, 60):
            a = pool.submit(ap.write_threshold, tmp_path, "main-hybrid", n)
            b = pool.submit(ap.write_wait, tmp_path, "main-hybrid", n)
            assert a.result() and b.result()
            assert store.threshold(SETTINGS) == n and store.wait(SETTINGS) == n
