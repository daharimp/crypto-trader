# ADR-101: Tell the AI which averages chose the side

- Status: accepted (paper only)
- Date: 2026-12-29
- Source: daily scheduled review of 2026-12-28.

## Context

The trend rule (ADR-044) compares the 50/200-bar averages in a trending market and the 10/30-bar
averages in a ranging one. The AI step was sent the side and only the 50/200 pair. On 2026-12-29
00:00 UTC the rule closed every ETH long and turned short with ETH near 1,575, above both its
50-bar (1,543) and 200-bar (1,528) averages. The 50/200 pair still said long, so the 10/30 pair
had decided: from the 4h closes stored with the trade reviews, 1,566.1 is under 1,568.7. The AI on
main-hybrid, not told, explained the short with "$1,575 is under the 200-bar $1,528".

## Evidence (EXP-2026-044, `research/run_exp044.py`, `research/EXP-2026-044-results.txt`)

All paper perps journals up to 2026-12-29 00:20 UTC, 1,704 AI calls:

- 396 calls quote both averages ("50-bar" or "SMA50"). In 81 (20%) the side is opposite to that
  pair, across 40 distinct coin and 4h-bar cases. No journal holds a breakout flip (ADR-077) or an
  AI-opened trade, which leaves the 10/30 pair, and the AI was not told.
- 677 claims say the price, or in a few cases the trend, is above or below one of those averages.
  The journaled price contradicts 39 of them (5.8%): 38 are about shorts, and most call the price
  "below" an average it is above.
- This counts wrong or missing beliefs. It does not show that better facts would have earned
  more, and the model's new answers cannot be replayed on past bars.

## Decision

Each question carries `rule` (ranging or trending, the deciding pair, its two values, its side),
read from the same closes and by the same function as the bot's signal, and the signed distance
of the price from the 50- and 200-bar averages. The shared prompt explains them and says that a
side against the 50/200 pair is on purpose, so that alone is no reason to skip or close (ADR-082).
It says the same of a held trade the rule disagrees with (a breakout flip or an AI-opened trade).

## Consequences

- The decider, challenger and orchestrator all get the facts. Their answers may change; what the
  AI is allowed to do does not. Its grades will show the effect.
- The rules-only accounts and the rule itself are untouched.
- No stop, size, leverage, ladder or loss limit changes and no run is reset.
- Undo: revert this commit.
