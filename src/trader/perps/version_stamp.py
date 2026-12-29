"""Which code and which AI setup made a decision or trade (ADR-105). Paper only.

Every ``AI_DECISION``, ``OPENED``, ``CLOSED`` and ``LIQUIDATED`` event a running account writes
carries two short labels, so results can be split by version:

* ``code_version``: the commit the image was built from (``TRADER_COMMIT``, set by the
  Dockerfile from ``scripts/ops/autodeploy.sh``), or ``unknown``;
* ``ai_version``: a hash of every prompt, the answer format and the AI settings, or ``none``
  when the account runs on its rules alone.

Labels only: nothing reads them to decide a trade, and old events without them stay valid.
"""

from __future__ import annotations

import hashlib
import json
import os

from . import ai_authority, ai_decisions, ai_panel, ai_ta

UNKNOWN = "unknown"
NO_AI = "none"
STAMPED = frozenset({"AI_DECISION", "OPENED", "CLOSED", "LIQUIDATED"})


def code_version() -> str:
    """The image's commit, or ``unknown`` (a build without it, or a run outside Docker)."""
    return os.environ.get("TRADER_COMMIT", "").strip()[:40] or UNKNOWN


def ai_version(cfg: ai_decisions.AiTradeDecisions) -> str:
    """
    A short hash that changes when a prompt, the answer format or an AI setting does.

    The account's AI mode is left out: a mode change is journaled as its own event.

    Args:
        cfg (AiTradeDecisions): ``ai_trade_decisions`` from ``configs/assistant.yaml``.

    Returns:
        str: 10 hex characters, the same on every machine and restart.
    """
    parts = [
        ai_decisions.SYSTEM,
        ai_decisions.NO_LADDER,
        ai_authority.PROMPT,
        ai_authority.EXITS_PROMPT,
        ai_panel.CHALLENGER,
        ai_panel.MACRO,
        ai_panel.ORCHESTRATOR,
        ai_ta.TA_SYSTEM,
        ai_decisions.AiAnswer.model_json_schema(),
        cfg.model_dump(mode="json"),
    ]
    return hashlib.sha256(json.dumps(parts, sort_keys=True).encode()).hexdigest()[:10]


def stamp(cfg: ai_decisions.AiTradeDecisions | None) -> dict[str, str]:
    """
    The labels for one running account; never raises.

    Args:
        cfg (AiTradeDecisions | None): Its AI settings, or None when it runs on rules alone.

    Returns:
        dict[str, str]: ``code_version`` and ``ai_version``.
    """
    try:
        ai = NO_AI if cfg is None else ai_version(cfg)
    except Exception:  # noqa: BLE001 - a label must never stop an account from starting
        ai = UNKNOWN
    return {"code_version": code_version(), "ai_version": ai}
