"""What may justify an AI ``skip`` of an entry the trend rule wants (ADR-082). Paper only.

From Dec 15 to Dec 17 2026 the $10k bots' entry skips were graded 3 right / 23 wrong. Almost
all of the wrong ones argued with the rule's direction: a long refused because the price was
below its 200-bar average, against the longer trend or in a "risk-off" market. The rule takes
such entries on purpose (10/30 averages while ranging, both directions, a stop on every
trade). EXP-2026-035 replayed every skip: refusing only the skips that argue with the
direction gained about +1.4R on the $10k bots at every mark tested (Dec 16 12:00, 20:00,
Dec 17 03:20 UTC) and changed nothing on the $500 twins, whose skips were about entry location
(chasing a drop, into a bounce, thin book, an event an hour away) and mostly saved money.
Caps on consecutive skips flipped sign with a few hours of price, so there is none.

So a skip must say why (``skip_basis``), and code refuses one whose basis is ``trend`` or
whose reason argues with the side by the same words the replay used. A refused skip means the
rule enters, as it would without the AI. Nothing here can open, size or widen anything.
"""

from __future__ import annotations

import re
from typing import Literal

SkipBasis = Literal["entry_location", "event", "liquidity", "trend"]
BASES = ("entry_location", "event", "liquidity", "trend")

# Reason: these are the words EXP-2026-035 validated, per side of the skipped entry, narrowed
# after review so location reasons survive: a short skipped for "a counter-trend bounce" or
# "into higher lows" is about where it enters, not which way. For a short, "risk-off" or
# "downtrend" support the entry, so they are not refused there.
_COUNTER = r"counter[- ]trend(?! (bounce|rally|squeeze|move|spike|pop))"
_AGAINST = r"against (the )?(longer|longer-term|higher[- ]timeframe|daily|4h)? ?trend"
AGAINST_DIRECTION = {
    "long": re.compile(
        rf"{_COUNTER}|{_AGAINST}|below (the )?(SMA ?200|200[- ](bar|day|period) (average|SMA|MA)"
        r"|200 SMA)|(under|beneath) (the )?SMA ?200|risk[_ -]off|bearish macro|extreme fear|"
        r"downtrend|down-trending|trending_down|lower highs",
        re.IGNORECASE,
    ),
    "short": re.compile(
        rf"{_COUNTER}|{_AGAINST}|above (the )?(SMA ?200|200[- ](bar|day|period) (average|SMA|MA)"
        r"|200 SMA)|risk[_ -]on|bullish macro|extreme greed|uptrend|trending_up",
        re.IGNORECASE,
    ),
}

REFUSED = (
    "skip argues with the trend rule's direction; the rule takes this side on purpose and "
    "the stop caps the risk (ADR-082)"
)

PROMPT = """ENTRY QUESTIONS (`entry` coins). Your default is hold: the entry opens with its
stop already set. The trend rule chose the side on purpose. It trades both ways and takes
entries against the longer trend while the market ranges, so these are NOT reasons to skip
and such skips are refused by code: the price is below (or above) the 200-bar average, the
entry is "counter-trend" or against the longer trend, the macro regime is risk-off (for a
long) or risk-on (for a short), fear & greed. Skip only for one of these, named in
`skip_basis`:
- entry_location: the entry chases a move that is already extended (a big drop or spike in
  the last few bars, far from the averages) or opens straight into a bounce against it;
- event: a high-impact scheduled event is due within the next few hours after `now_utc`;
- liquidity: the order book is too thin to fill near this price.
Say the numbers in `reason`. A skip waits only one bar: you will be asked again next bar,
so do not skip the same entry bar after bar for the same reason once it has passed."""


def skip_refusal(side: str, basis: str | None, reason: str) -> str | None:
    """
    Why an entry ``skip`` may not stand, or None when it may.

    Args:
        side (str): Side of the entry the rule wants (``long`` or ``short``).
        basis (str | None): The model's ``skip_basis``; None when it gave none.
        reason (str): The model's stated reason.

    Returns:
        str | None: The refusal text, or None.
    """
    if basis == "trend":
        return REFUSED
    pattern = AGAINST_DIRECTION.get(side)
    if pattern is not None and pattern.search(reason or ""):
        return REFUSED
    return None
