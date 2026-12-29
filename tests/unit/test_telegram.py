"""Telegram bot for alerts and one-tap approval (ADR-088). Offline: a fake transport."""

from __future__ import annotations

import io
import json
import urllib.error
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from trader.perps import approvals as ap
from trader.session.alerts import Alerter
from trader.session.telegram import (
    TelegramClient,
    TelegramError,
    handle_update,
    poll_answers,
    tap_data,
)

TOKEN = "123456:FAKE-token-for-tests"
OWNER = "4242"
SETTINGS = ap.ApprovalSettings(20, 70, Decimal("0.5"))


class Fake:
    """Records every call; answers ok (or the queued replies)."""

    def __init__(self, replies: list[Any] | None = None) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.replies = list(replies or [])

    def __call__(self, req: Any, timeout: float) -> Any:
        method = req.full_url.rsplit("/", 1)[1]
        self.calls.append((method, json.loads(req.data)))
        reply = self.replies.pop(0) if self.replies else {"ok": True, "result": True}
        if isinstance(reply, Exception):
            raise reply
        return io.BytesIO(json.dumps(reply).encode())

    def methods(self) -> list[str]:
        return [m for m, _ in self.calls]


def _client(fake: Fake, chat: str | None = OWNER) -> TelegramClient:
    return TelegramClient(TOKEN, chat, post=fake)


def _pending(root: Path) -> ap.Proposal:
    p = ap.Proposal(
        id="20261217T200000-BTC-ab12", account="main-hybrid", market="BTC", side="long",
        created_at="2026-12-17T20:00:00+00:00", expires_at="2026-12-17T20:20:00+00:00",
        bar_close="2026-12-17T20:00:00+00:00", price="45000", token="tok-1",
    )  # fmt: skip
    ap.ApprovalStore(root, "main-hybrid").save([p], [], SETTINGS)
    return p


def _press(data: str, chat: str = OWNER) -> dict[str, Any]:
    msg = {"message_id": 7, "chat": {"id": int(chat)}}
    return {"update_id": 1, "callback_query": {"id": "cq", "data": data, "message": msg}}


def test_send_puts_one_row_of_buttons_and_needs_a_chat() -> None:
    fake = Fake()
    assert _client(fake).send("hi", [("Take", "a|x|1|take"), ("Skip", "a|x|1|skip")])
    method, body = fake.calls[0]
    assert method == "sendMessage" and body["chat_id"] == OWNER
    assert [b["text"] for b in body["reply_markup"]["inline_keyboard"][0]] == ["Take", "Skip"]
    assert not _client(fake, chat=None).send("hi") and len(fake.calls) == 1


def test_errors_never_carry_the_token() -> None:
    fake = Fake([urllib.error.URLError(f"bad host /bot{TOKEN}/x"), {"ok": False}])
    with pytest.raises(TelegramError) as e:
        _client(fake).call("getMe", {})
    assert TOKEN not in str(e.value) and "<token>" in str(e.value)
    with pytest.raises(TelegramError):
        _client(fake).call("getMe", {})
    assert not _client(Fake([OSError(TOKEN)])).send("x")  # a failed send is just False


def test_owner_press_records_the_tap_and_clears_the_buttons(tmp_path: Path) -> None:
    p = _pending(tmp_path)
    fake = Fake()
    handle_update(_client(fake), _press(tap_data("main-hybrid", p.id, "take")), tmp_path, list)
    store = ap.ApprovalStore(tmp_path, "main-hybrid")
    assert store.answer(p) == "take"
    assert fake.methods() == ["answerCallbackQuery", "editMessageReplyMarkup"]
    assert "recorded" in fake.calls[0][1]["text"]
    assert len(tap_data("degen-hybrid-500", p.id, "skip").encode()) <= 64


def test_presses_from_another_chat_or_too_late_do_nothing(tmp_path: Path) -> None:
    p = _pending(tmp_path)
    fake = Fake()
    data = tap_data("main-hybrid", p.id, "take")
    handle_update(_client(fake), _press(data, chat="999"), tmp_path, list)
    handle_update(_client(fake, chat=None), _press(data), tmp_path, list)
    assert fake.calls == [] and ap.ApprovalStore(tmp_path, "main-hybrid").answer(p) is None
    handle_update(_client(fake), _press(tap_data("main-hybrid", "gone-1", "take")), tmp_path, list)
    assert fake.calls[0][1]["text"].startswith("Too late")
    handle_update(_client(fake), _press("junk"), tmp_path, list)
    assert fake.calls[-1][1]["text"] == "Not understood"


def test_start_gives_the_chat_id_only_during_setup(tmp_path: Path) -> None:
    start = {"update_id": 2, "message": {"chat": {"id": 555}, "text": "/start"}}
    fake = Fake()
    handle_update(_client(fake, chat=None), start, tmp_path, list)
    assert "555" in fake.calls[0][1]["text"]
    fake2 = Fake()
    handle_update(_client(fake2), start, tmp_path, list)  # set up: strangers get nothing
    assert fake2.calls == []


def test_threshold_command_sets_every_approval_account(tmp_path: Path) -> None:
    _pending(tmp_path)
    fake = Fake()

    def msg(text: str) -> dict[str, Any]:
        return {"update_id": 3, "message": {"chat": {"id": int(OWNER)}, "text": text}}

    handle_update(_client(fake), msg("/threshold 55"), tmp_path, lambda: ["main-hybrid"])
    assert ap.ApprovalStore(tmp_path, "main-hybrid").threshold(SETTINGS) == 55
    handle_update(_client(fake), msg("/threshold 500"), tmp_path, lambda: ["main-hybrid"])
    assert "must be" in fake.calls[-1][1]["text"]
    handle_update(_client(fake), msg("/threshold"), tmp_path, lambda: ["main-hybrid"])
    assert fake.calls[-1][1]["text"].startswith("Usage")


def test_poll_moves_the_offset_and_survives_errors(tmp_path: Path) -> None:
    p = _pending(tmp_path)
    press = _press(tap_data("main-hybrid", p.id, "skip"))
    press["update_id"] = 10
    fake = Fake([TelegramError("down"), {"ok": True, "result": [press]}])
    rounds = iter([False, False, True])
    poll_answers(_client(fake), tmp_path, stop=lambda: next(rounds), sleep=lambda s: None)
    assert ap.ApprovalStore(tmp_path, "main-hybrid").answer(p) == "skip"
    assert fake.calls[0][0] == "getUpdates"


def test_alerter_also_sends_to_telegram_without_ntfy() -> None:
    fake = Fake()
    a = Alerter(None, "ntfy", "[main hybrid]", telegram=_client(fake))
    assert a.send("SHORT SOL @ 100", title="Approve short SOL?", buttons=[("Take", "a|m|1|take")])
    body = fake.calls[0][1]
    assert body["text"].startswith("[main hybrid] Approve short SOL?\nSHORT SOL")
    assert body["reply_markup"]["inline_keyboard"][0][0]["callback_data"] == "a|m|1|take"
    assert not Alerter(None, "ntfy", "x").send("nothing configured")


def test_wait_and_settings_commands(tmp_path: Path) -> None:
    _pending(tmp_path)
    fake = Fake()

    def msg(text: str) -> dict[str, Any]:
        return {"update_id": 4, "message": {"chat": {"id": int(OWNER)}, "text": text}}

    names = lambda: ["main-hybrid"]  # noqa: E731
    handle_update(_client(fake), msg("/wait 0"), tmp_path, names)
    assert ap.ApprovalStore(tmp_path, "main-hybrid").wait(SETTINGS) == 0
    assert "no wait" in fake.calls[-1][1]["text"]
    handle_update(_client(fake), msg("/wait 999"), tmp_path, names)
    assert "must be" in fake.calls[-1][1]["text"]
    handle_update(_client(fake), msg("/settings"), tmp_path, names)
    assert fake.calls[-1][1]["text"].startswith(
        "main-hybrid: wait 0 min, auto-take at confidence 70+"
    )

    for bad in ("/wait \u00b2", "/wait --5", "/wait soon"):  # never silent, never applied
        handle_update(_client(fake), msg(bad), tmp_path, names)
        assert "Usage" in fake.calls[-1][1]["text"]
    assert ap.ApprovalStore(tmp_path, "main-hybrid").wait(SETTINGS) == 0
