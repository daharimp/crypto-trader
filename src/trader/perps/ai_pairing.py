"""Match each AI call to the question it answers (ADR-090). Paper only.

A coin that flips is asked about twice on one bar: the position the rule closes and the entry
the other way. The model answers both. Before ADR-090 the first answer (about the position) was
read as the entry's and the second, the real entry answer, was dropped as "repeated coin", so a
``skip`` of a flip entry never counted. Nothing here can open, size or widen anything.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .ai_decisions import AiCall, Question

# The calls each kind of question takes; full authority adds ``open`` (ADR-087).
ALLOWED: dict[str, set[str]] = {
    "position": {"hold", "take_profit", "tighten_stop", "close"},
    "entry": {"hold", "skip"},
    "reentry": {"hold", "enter"},
    "flat": {"hold"},
}
REPEATED = "repeated coin"
CLOSING = "the rule closes this position on this bar"


def pair(
    calls: list[AiCall], qs: list[Question]
) -> list[tuple[AiCall, Question | None, str | None]]:
    """
    Give every call its question and, where it is already known, why it may not apply.

    A call goes to the question its action fits. ``hold`` fits both questions of a flipping
    coin, so it follows the order asked; a lone ``hold`` is about the entry. An answer about
    the closing position is journaled as refused, so it is never graded as a view on the entry.

    Args:
        calls (list[AiCall]): The model's calls, in its order.
        qs (list[Question]): What was asked.

    Returns:
        list[tuple[AiCall, Question | None, str | None]]: Call, its question (None when the
            coin was not asked about) and a refusal or None.
    """
    asked: dict[str, list[Question]] = {}
    for q in qs:
        asked.setdefault(q.market, []).append(q)
    left = {m: list(own) for m, own in asked.items()}
    out: list[tuple[AiCall, Question | None, str | None]] = []
    for i, c in enumerate(calls):
        if c.market not in asked:
            out.append((c, None, None))
            continue
        open_qs = left[c.market]
        if not open_qs:
            out.append((c, asked[c.market][-1], REPEATED))
            continue
        if c.action == "hold":
            more = any(later.market == c.market for later in calls[i + 1 :])
            q = open_qs[0] if more else open_qs[-1]
        else:
            q = next((x for x in open_qs if c.action in ALLOWED[x.kind]), open_qs[-1])
        open_qs.remove(q)
        closing = q.kind == "position" and len(asked[c.market]) > 1
        out.append((c, q, CLOSING if closing else None))
    return out
