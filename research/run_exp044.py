"""EXP-2026-044: does the AI know which averages chose the side it is asked about?

The trend rule reads the 10/30-bar averages while a market ranges and the 50/200-bar averages
otherwise. The AI was sent only the 50/200 pair and the side. This reads the bots' own journals
and counts, over the AI's calls:

1. calls that quote both the 50- and the 200-bar average, and how many of those have the side
   opposite to that pair ("50-bar" and "SMA50" spellings). There the 50/200 pair cannot have chosen the side.
2. claims of the form "above/below the 50-bar $X", and how many contradict the journaled price
   by more than 0.2%.

Run: ``uv run python research/run_exp044.py <logs dir> [until, ISO UTC]``. Past paper data only.
It counts wrong or unexplained beliefs; it does not show what a correct one would have earned.
"""

from __future__ import annotations

import json
import re
import sys
from collections import Counter
from pathlib import Path

NUM = r"[^$\d]{0,25}\$?(\d[\d,]*\.?\d*)"
FAST, SLOW = (re.compile(rf"(?:{n}-bar|SMA ?{n}\b){NUM}", re.I) for n in (50, 200))
CLAIM = re.compile(
    r"\b(above|below|under|beneath)\b[^.;()]{0,14}?\b(?:SMA ?)?(50|200)(?:-bar)?\b"
    r"(?: average| MA| SMA|'s)?(?: at| \(|\s)*\$?(\d[\d,]*\.?\d*)",
    re.I,
)


def near(text: str, price: float) -> float | None:
    """The quoted number when it can be an average of this coin (within 40% of the price)."""
    value = float(text.replace(",", "").rstrip("."))
    return value if 0.6 < value / price < 1.6 else None


def main(logs: Path, until: str) -> None:
    """Print every contradicting claim, then the counts."""
    n: Counter[str] = Counter()
    bars: set[tuple[str, str, int]] = set()
    for path in sorted(logs.glob("perps-*-events.jsonl")):
        account = path.name[len("perps-") : -len("-events.jsonl")]
        for line in path.read_text(encoding="utf-8").splitlines():
            e = json.loads(line)
            if e["event"] != "AI_DECISION" or not e.get("price") or e["at_utc"] >= until:
                continue
            n["AI calls"] += 1
            price, why = float(e["price"]), e["reason"]
            found = [near(m[1], price) if (m := p.search(why)) else None for p in (FAST, SLOW)]
            if found[0] is not None and found[1] is not None:
                n["1. quote both averages"] += 1
                if ("long" if found[0] > found[1] else "short") != e["side"]:
                    n["1. side is opposite to the quoted 50/200 pair"] += 1
                    at = e["at_utc"]
                    bars.add((e["market"], at[:10], int(at[11:13]) // 4))
            for m in CLAIM.finditer(why):
                avg = near(m[3], price)
                if avg is None:
                    continue
                n["2. above/below claims"] += 1
                if (m[1].lower() == "above") != (price > avg) and abs(price / avg - 1) > 0.002:
                    n["2. claims the price contradicts"] += 1
                    print(e["at_utc"][:16], account, e["market"], e["side"], price, "|", m[0])
    for k in sorted(n):
        print(f"  {k}: {n[k]}")
    print(f"  1. distinct coin and 4h bar among the opposite ones: {len(bars)}")


if __name__ == "__main__":
    main(Path(sys.argv[1]), sys.argv[2] if len(sys.argv) > 2 else "9999")
