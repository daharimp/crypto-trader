"""Telegram bot for alerts and one-tap trade approval (ADR-088). Paper only.

Owner, 2026-12-17 20:58 UTC: "lets do telegram?". The server only *calls out* to Telegram's Bot
API (``https://api.telegram.org``), so the Take/Skip buttons work from anywhere without the
phone being on Tailscale and without exposing the server.

* ``TelegramClient.send`` posts a message to the owner's chat, optionally with inline buttons.
  Every bot container may send.
* ``poll_answers`` runs in one container only (the ``approvals`` service; Telegram allows one
  reader per bot). It long-polls for button presses and commands from the owner's chat and
  turns a press into a tap through ``trader.perps.approvals.write_answer`` (which checks the
  proposal is still pending). Messages from any other chat are ignored, except that ``/start``
  answers with that chat's id while ``TELEGRAM_CHAT_ID`` is not set, for the one-time setup.

The bot token is read only from the environment (``TELEGRAM_BOT_TOKEN``) and never logged:
error texts are cleaned of it before they are raised or printed.
"""

from __future__ import annotations

import json
import logging
import os
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

TOKEN_ENV = "TELEGRAM_BOT_TOKEN"
CHAT_ENV = "TELEGRAM_CHAT_ID"
API = "https://api.telegram.org"
MAX_TEXT = 4000  # Telegram's limit is 4096 characters
POLL_SECONDS = 50
SEND_SECONDS = 5  # Reason: an alert never holds a trading loop for long

Post = Callable[[urllib.request.Request, float], Any]


class TelegramError(RuntimeError):
    """A Bot API call failed (the message never contains the token)."""


def _default_post(req: urllib.request.Request, timeout: float) -> Any:
    return urllib.request.urlopen(req, timeout=timeout)  # noqa: S310 - fixed https API host


class TelegramClient:
    """A minimal Bot API client for one bot and one owner chat."""

    def __init__(self, token: str, chat_id: str | None, post: Post | None = None) -> None:
        """
        Args:
            token (str): Bot token from BotFather (environment only).
            chat_id (str | None): The owner's chat; None until the one-time setup.
            post (Post | None): Transport (tests inject a fake).
        """
        self._token, self.chat_id = token, chat_id
        self._post = post or _default_post

    @classmethod
    def from_env(cls) -> TelegramClient | None:
        """A client from ``TELEGRAM_BOT_TOKEN``/``TELEGRAM_CHAT_ID``, or None without a token."""
        token = os.environ.get(TOKEN_ENV, "").strip()
        if not token:
            return None
        return cls(token, os.environ.get(CHAT_ENV, "").strip() or None)

    def call(self, method: str, params: dict[str, Any], timeout: float = 15) -> Any:
        """
        Call one Bot API method.

        Args:
            method (str): e.g. ``sendMessage``.
            params (dict[str, Any]): JSON parameters.
            timeout (float): Seconds.

        Returns:
            Any: The ``result`` field.

        Raises:
            TelegramError: On any failure (token removed from the text).
        """
        req = urllib.request.Request(
            f"{API}/bot{self._token}/{method}",
            data=json.dumps(params).encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with self._post(req, timeout) as resp:
                body = json.loads(resp.read().decode())
        except urllib.error.HTTPError as exc:
            raise TelegramError(self._clean(f"{method}: HTTP {exc.code}")) from None
        except Exception as exc:  # noqa: BLE001 - one error type, token never in the text
            raise TelegramError(self._clean(f"{method}: {type(exc).__name__}: {exc}")) from None
        if not isinstance(body, dict) or not body.get("ok"):
            desc = body.get("description", "") if isinstance(body, dict) else ""
            raise TelegramError(self._clean(f"{method}: {desc}"))
        return body.get("result")

    def _clean(self, text: str) -> str:
        return text.replace(self._token, "<token>")[:300]

    def send(self, text: str, buttons: list[tuple[str, str]] | None = None) -> bool:
        """
        Send a message to the owner's chat.

        Args:
            text (str): Plain text.
            buttons (list[tuple[str, str]] | None): Inline buttons as ``(label, data)``, data up
                to 64 bytes; one row.

        Returns:
            bool: True if delivered (False without a chat id or on failure).
        """
        if not self.chat_id:
            return False
        params: dict[str, Any] = {
            "chat_id": self.chat_id,
            "text": text[:MAX_TEXT],
            "disable_web_page_preview": True,
        }
        if buttons:
            row = [{"text": label, "callback_data": data[:64]} for label, data in buttons]
            params["reply_markup"] = {"inline_keyboard": [row]}
        try:
            self.call("sendMessage", params, timeout=SEND_SECONDS)
            return True
        except TelegramError as exc:
            log.error(f"telegram send failed: {exc}")
            return False


def tap_data(account: str, proposal_id: str, action: str) -> str:
    """Callback data for a Take/Skip button: ``a|<account>|<id>|<action>`` (under 64 bytes)."""
    return f"a|{account}|{proposal_id}|{action}"


def handle_update(
    client: TelegramClient,
    update: dict[str, Any],
    root: Path,
    accounts: Callable[[], list[str]],
) -> None:
    """
    Act on one update: a button press, ``/start``, or ``/threshold [N]``.

    Args:
        client (TelegramClient): The bot.
        update (dict[str, Any]): One Bot API update.
        root (Path): ``data/approvals``.
        accounts (Callable[[], list[str]]): Accounts with approval on (have a bot file).
    """
    from trader.perps.approvals import ApprovalStore, write_answer, write_threshold

    if (cq := update.get("callback_query")) is not None:
        chat = str(((cq.get("message") or {}).get("chat") or {}).get("id", ""))
        if not client.chat_id or chat != client.chat_id:
            return  # Reason: only the owner's chat may tap.
        parts = str(cq.get("data", "")).split("|")
        reply = "Not understood"
        if len(parts) == 4 and parts[0] == "a":
            _, account, pid, action = parts
            pending, _ = ApprovalStore(root, account).load()
            p = next((x for x in pending if x.id == pid), None)
            if p is None:
                reply = "Too late: already decided"
            elif write_answer(root, account, pid, p.token, action):
                reply = f"{action.title()} recorded; the bot acts within a minute"
            else:
                reply = "Could not record it"
        _quiet(client, "answerCallbackQuery", {"callback_query_id": cq.get("id"), "text": reply})
        msg = cq.get("message") or {}
        if reply.endswith("minute") or reply.startswith("Too late"):
            _quiet(
                client,
                "editMessageReplyMarkup",
                {"chat_id": chat, "message_id": msg.get("message_id"), "reply_markup": {}},
            )
        return
    msg = update.get("message") or {}
    chat = str((msg.get("chat") or {}).get("id", ""))
    text = str(msg.get("text", "")).strip()
    if text.startswith("/start") and not client.chat_id:
        # Reason: the one-time setup needs the owner's chat id; it is not a secret.
        _quiet(client, "sendMessage", {"chat_id": chat, "text": f"Your chat id is {chat}. "
               f"Put {CHAT_ENV}={chat} in the server's .env and restart."})  # fmt: skip
        return
    if not client.chat_id or chat != client.chat_id:
        return
    if text.startswith("/threshold"):
        arg = text.split()[1:2]
        names = accounts()
        if arg and arg[0].lstrip("-").isdigit():
            value = int(arg[0])
            ok = [a for a in names if write_threshold(root, a, value)]
            client.send(
                f"Auto-take threshold set to {value} on {', '.join(ok)}"
                if ok
                else "Threshold must be 0-100 (101 = never)"
            )
        else:
            client.send(
                "Usage: /threshold 70. An unanswered proposal goes ahead when the AI's "
                "confidence is at least this; 101 = never."
            )


def _quiet(client: TelegramClient, method: str, params: dict[str, Any]) -> None:
    try:
        client.call(method, params)
    except TelegramError as exc:
        log.warning(f"telegram {method} failed: {exc}")


def poll_answers(
    client: TelegramClient,
    root: Path,
    stop: Callable[[], bool] = lambda: False,
    sleep: Callable[[float], None] = time.sleep,
) -> None:
    """
    Long-poll the bot for presses and commands until ``stop()`` (run in a thread).

    Args:
        client (TelegramClient): The bot.
        root (Path): ``data/approvals``.
        stop (Callable[[], bool]): Ends the loop when True.
        sleep (Callable[[float], None]): Back-off after an error.
    """

    def accounts() -> list[str]:
        return sorted(p.stem for p in root.glob("*.json"))

    offset = 0
    while not stop():
        try:
            updates = client.call(
                "getUpdates",
                {
                    "offset": offset,
                    "timeout": POLL_SECONDS,
                    "allowed_updates": ["callback_query", "message"],
                },
                timeout=POLL_SECONDS + 10,
            )
        except TelegramError as exc:
            log.warning(f"telegram poll failed: {exc}")
            sleep(15)
            continue
        for u in updates or []:
            offset = max(offset, int(u.get("update_id", 0)) + 1)
            try:
                handle_update(client, u, root, accounts)
            except Exception as exc:  # noqa: BLE001 - one bad update must not stop the bot
                log.error(f"telegram update failed: {type(exc).__name__}")
