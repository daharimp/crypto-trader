"""Owner alerts for forward sessions (UD-10: console/log, plus one push or chat channel).

Set ``ALERT_WEBHOOK_URL`` (and optionally ``ALERT_WEBHOOK_KIND``: ``ntfy``, ``slack``,
``discord``) to receive critical events on a phone. Alert failures are logged, never raised.
"""

from __future__ import annotations

import json
import os
import urllib.request
from collections.abc import Callable
from typing import Any

from trader.common.logging import get_logger
from trader.domain.enums import EventType

from .telegram import TelegramClient

log = get_logger("alerts")

CRITICAL = {
    EventType.KILL_SWITCH_ENGAGED,
    EventType.KILL_SWITCH_DISENGAGED,
    EventType.CIRCUIT_BREAKER_OPENED,
    EventType.DAILY_LOCKOUT_STARTED,
    EventType.RECONCILIATION_FAILED,
    EventType.EXECUTION_ERROR,
    EventType.ORDER_FILLED,
    EventType.STOP_TRIGGERED,
    EventType.RUN_FAILED,
    EventType.COOLDOWN_STARTED,
}


def _summary(event: EventType, payload: Any) -> str:
    """
    One-line human summary of an event.

    Args:
        event (EventType): Event type.
        payload (Any): Event payload (model or dict).

    Returns:
        str: Summary text.
    """
    p = payload.model_dump(mode="json") if hasattr(payload, "model_dump") else dict(payload or {})
    if event == EventType.ORDER_FILLED:
        return (
            f"FILLED {p.get('order_intent_id')}: {p.get('filled_quantity')} @ "
            f"{p.get('average_fill_price')} (fee ${p.get('fees_usd')})"
        )
    keys = ("reason", "trigger", "drawdown_pct", "daily_loss_pct", "differences", "message")
    detail = ", ".join(f"{k}={p[k]}" for k in keys if k in p)
    return f"{event.value} {detail}".strip()


def _header(text: str) -> str:
    """A header-safe value: ASCII, no separators ntfy's action format would split on."""
    clean = text.encode("ascii", "replace").decode()
    return "".join(" " if c in ",;\r\n" else c for c in clean)[:120]


class Alerter:
    """Sends selected events to a webhook."""

    def __init__(
        self,
        url: str | None,
        kind: str = "ntfy",
        prefix: str = "trader",
        post: Callable[[urllib.request.Request], Any] | None = None,
        telegram: TelegramClient | None = None,
    ) -> None:
        """
        Create an alerter (no-op without a URL).

        Args:
            url (str | None): Webhook URL.
            kind (str): ``ntfy``, ``slack``, or ``discord``.
            prefix (str): Text prefix (e.g. ``[LIVE]``).
            post (Callable | None): Transport (tests inject a fake).
            telegram (TelegramClient | None): Also send every message to Telegram (ADR-088).
        """
        self.url, self.kind, self.prefix = url, kind, prefix
        self.telegram = telegram
        self._post = post or (lambda req: urllib.request.urlopen(req, timeout=5))  # noqa: S310

    @classmethod
    def from_env(cls, prefix: str) -> Alerter:
        """
        Build from ``ALERT_WEBHOOK_URL`` / ``ALERT_WEBHOOK_KIND``.

        Args:
            prefix (str): Text prefix.

        Returns:
            Alerter: Alerter.
        """
        return cls(
            os.environ.get("ALERT_WEBHOOK_URL") or None,
            os.environ.get("ALERT_WEBHOOK_KIND", "ntfy"),
            prefix,
            telegram=TelegramClient.from_env(),
        )

    def send(
        self,
        text: str,
        title: str | None = None,
        actions: list[tuple[str, str, str]] | None = None,
        buttons: list[tuple[str, str]] | None = None,
    ) -> bool:
        """
        Send a message.

        Args:
            text (str): Message.
            title (str | None): Notification title (ntfy only).
            actions (list[tuple[str, str, str]] | None): ntfy action buttons as
                ``(kind, label, url)``, kind ``view`` or ``http`` (POST, no body); ADR-088.
            buttons (list[tuple[str, str]] | None): Telegram inline buttons ``(label, data)``.

        Returns:
            bool: True if delivered anywhere (False without a channel or on failure).
        """
        msg = f"{self.prefix} {text}"
        log.warning(msg, extra={"event_type": "ALERT"})
        sent = self._ntfy(msg, title, actions) if self.url else False
        if self.telegram is not None:
            # Reason: after ntfy, so a slow Telegram never delays the existing alert channel.
            head = f"{self.prefix} {title}\n" if title else f"{self.prefix} "
            sent = self.telegram.send(head + text, buttons) or sent
        return sent

    def _ntfy(
        self, msg: str, title: str | None, actions: list[tuple[str, str, str]] | None
    ) -> bool:
        """POST to the webhook; True if delivered."""
        assert self.url is not None
        if self.kind == "slack":
            body, ctype = json.dumps({"text": msg}).encode(), "application/json"
        elif self.kind == "discord":
            body, ctype = json.dumps({"content": msg}).encode(), "application/json"
        else:
            body, ctype = msg.encode(), "text/plain"
        headers = {"Content-Type": ctype}
        if self.kind == "ntfy":
            if title:
                headers["Title"] = _header(title)
            if actions:
                # Reason: clear=true removes the notification once the tap is recorded.
                headers["Actions"] = "; ".join(
                    f"{k}, {_header(label)}, {url}, clear=true" for k, label, url in actions[:3]
                )
        req = urllib.request.Request(self.url, data=body, headers=headers, method="POST")
        try:
            self._post(req)
            return True
        except Exception as exc:  # noqa: BLE001 - alerts must never stop trading controls
            log.error(f"alert delivery failed: {exc}")
            return False

    def on_event(self, event: EventType, payload: Any) -> None:
        """
        Hook for ``RunState.on_event``: forward critical events.

        Args:
            event (EventType): Event type.
            payload (Any): Payload.
        """
        if event in CRITICAL:
            self.send(_summary(event, payload))
