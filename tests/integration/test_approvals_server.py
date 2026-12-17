"""One-tap approval page server (ADR-088): routes, writes, refusals."""

from __future__ import annotations

import json
import threading
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Iterator
from decimal import Decimal
from pathlib import Path

import pytest

from trader.perps.approvals import ApprovalSettings, ApprovalStore, Proposal
from trader.ui.approvals_server import serve

SETTINGS = ApprovalSettings(wait_minutes=10, auto_take_min_confidence=70, max_drift_r=Decimal(1))
PID = "20261217T200000-SOL-ab12"
TOKEN = "secret-token-123"


def _proposal(**kw: object) -> Proposal:
    base: dict[str, object] = {
        "id": PID,
        "account": "main-hybrid",
        "market": "SOL",
        "side": "long",
        "created_at": "2026-12-17T20:00:00+00:00",
        "expires_at": "2026-12-17T20:10:00+00:00",
        "bar_close": "2026-12-17T20:00:00+00:00",
        "price": "150",
        "token": TOKEN,
        "stop_price": "145",
        "take_profits": ["155", "160"],
        "collateral_usd": "200",
        "leverage": "3",
        "risk_usd": "20",
        "confidence": 75,
        "confidence_source": "ai",
        "reason": "<script>alert(1)</script> trend up",
    }
    base.update(kw)
    return Proposal(**base)  # type: ignore[arg-type]


@pytest.fixture
def root(tmp_path: Path) -> Path:
    r = tmp_path / "approvals"
    done = _proposal(id="20261217T190000-ETH-cd34", outcome="taken", fill_price="3000")
    ApprovalStore(r, "main-hybrid").save([_proposal()], [done], SETTINGS)
    return r


@pytest.fixture
def base(root: Path) -> Iterator[str]:
    httpd = serve(root, "127.0.0.1", 0)
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}"
    httpd.shutdown()


def _req(url: str, method: str = "GET", headers: dict[str, str] | None = None) -> tuple[int, bytes]:
    req = urllib.request.Request(url, method=method, headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


def _answer(base: str, prefix: str = "", **kw: str) -> int:
    q = {"account": "main-hybrid", "id": PID, "token": TOKEN, "action": "take", **kw}
    qs = urllib.parse.urlencode(q)
    return _req(f"{base}{prefix}/api/answer?{qs}", "POST")[0]


@pytest.mark.parametrize("prefix", ["", "/approve"])
def test_page_served_without_external_assets(base: str, prefix: str) -> None:
    req = urllib.request.Request(f"{base}{prefix}/")
    with urllib.request.urlopen(req, timeout=10) as r:
        body = r.read().decode()
        assert r.status == 200 and r.headers["Cache-Control"] == "no-store"
        assert "default-src 'none'" in r.headers["Content-Security-Policy"]
    assert "Approve trades" in body and "addEventListener" in body
    assert "onclick" not in body and "http://" not in body and "https://" not in body
    assert "innerHTML" not in body
    assert _req(base + "/approve")[0] == 200


def test_state_lists_pending_with_token_and_threshold(base: str, root: Path) -> None:
    code, body = _req(base + "/approve/api/state")
    data = json.loads(body)
    assert code == 200
    [acct] = data["accounts"]
    assert acct["account"] == "main-hybrid" and acct["threshold"] == 70
    assert acct["pending"][0]["token"] == TOKEN
    assert acct["recent"][0]["fill_price"] == "3000"


def test_state_empty_when_no_files(tmp_path: Path) -> None:
    httpd = serve(tmp_path / "missing", "127.0.0.1", 0)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        code, body = _req(f"http://127.0.0.1:{httpd.server_address[1]}/api/state")
        assert code == 200 and json.loads(body)["accounts"] == []
    finally:
        httpd.shutdown()


@pytest.mark.parametrize("prefix", ["", "/approve"])
def test_answer_with_right_token_writes_the_tap(base: str, root: Path, prefix: str) -> None:
    assert _answer(base, prefix, action="skip") == 200
    raw = json.loads((root / "answers" / "main-hybrid" / f"{PID}.json").read_text())
    assert raw["action"] == "skip" and raw["token"] == TOKEN
    assert ApprovalStore(root, "main-hybrid").answer(_proposal()) == "skip"


def test_answer_wrong_token_or_unknown_id_is_conflict(base: str, root: Path) -> None:
    assert _answer(base, token="wrong") == 409
    assert _answer(base, id="20261217T200000-BTC-ffff") == 409
    assert _answer(base, account="degen") == 409
    assert not (root / "answers").exists()


@pytest.mark.parametrize(
    "kw",
    [
        {"account": "Main_Hybrid"},
        {"account": "../etc"},
        {"account": ""},
        {"action": "buy"},
        {"id": "../../x"},
        {"token": ""},
    ],
)
def test_answer_bad_params_are_400(base: str, root: Path, kw: dict[str, str]) -> None:
    assert _answer(base, **kw) == 400
    assert not (root / "answers").exists()


def test_threshold_set_and_invalid(base: str, root: Path) -> None:
    url = base + "/api/threshold?account=main-hybrid&value="
    assert _req(url + "85", "POST")[0] == 200
    settings = json.loads((root / "settings" / "main-hybrid.json").read_text())
    assert settings["auto_take_min_confidence"] == 85
    assert json.loads(_req(base + "/api/state")[1])["accounts"][0]["threshold"] == 85
    assert _req(base + "/approve/api/threshold?account=main-hybrid&value=101", "POST")[0] == 200
    for bad in ("102", "-1", "abc", "", "50.5"):
        assert _req(url + bad, "POST")[0] == 400
    assert _req(base + "/api/threshold?account=degen&value=50", "POST")[0] == 409
    assert _req(base + "/api/threshold?account=BAD!&value=50", "POST")[0] == 400


def test_unknown_paths_and_methods(base: str) -> None:
    assert _req(base + "/nope")[0] == 404
    assert _req(base + "/approve/api/nope", "POST")[0] == 404
    assert _req(base + "/api/state", "PUT")[0] == 405
    assert _req(base + "/api/answer", "DELETE")[0] == 405


def test_cross_origin_post_refused_same_origin_allowed(base: str, root: Path) -> None:
    qs = f"account=main-hybrid&id={PID}&token={TOKEN}&action=take"
    evil = {"Origin": "https://evil.example"}
    assert _req(f"{base}/api/answer?{qs}", "POST", evil)[0] == 403
    assert not (root / "answers").exists()
    same = {"Origin": base}
    assert _req(f"{base}/api/answer?{qs}", "POST", same)[0] == 200


def test_large_body_refused(base: str) -> None:
    req = urllib.request.Request(
        base + "/api/threshold?account=main-hybrid&value=50", data=b"x" * 10_000, method="POST"
    )
    with pytest.raises(urllib.error.HTTPError) as e:
        urllib.request.urlopen(req, timeout=10)
    assert e.value.code == 413
