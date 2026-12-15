# ADR-070: Grade the AI's calls over a day, count one market move once, tell it what it banked

- Status: accepted (paper only)
- Date: 2026-12-15
- Found by: the daily scheduled review of 2026-12-14; owner: "Do it" and "improve on the last
  runs with ai analysis though"

## Context

The AI step (ADR-059) grades each of its calls `follow_bars` bars later (ADR-060) and feeds
the tally back as `your_track_record`. With `follow_bars: 6` an hourly bot (degen) was graded
after 6 hours, a 4-hour bot (main) after a day.

On 2026-12-13 one ~4% market-wide bounce turned ten degen "hold" calls of the same bar into
ten "wrong" grades. At 00:03 UTC Dec 14 the degen AI cited those grades and closed BNB, BTC,
DOGE, ETH and XRP shorts near -0.1R and banked half of LINK and SOL; main held the same
coins. That gave up about $90 against holding in one day (review of 2026-12-14).

The model was also not told how often it had already banked part of a position, so it kept
taking 25-30% at the same ~2R every hour (review of 2026-12-11).

## Replay

Real Kraken 1h and 4h candles for the nine coins (Nov 15 to Dec 15, fetched on the owner's
Mac, ops branch `candles-2026-12-15`, forming bar dropped). Every graded AI call in the ops
logs was re-graded at several horizons and compared with where the price stood at Dec 15
01:00 UTC (only calls with at least a day after them):

| bot (bar) | horizon | grades that agree with the later outcome |
|---|---|---|
| degen (1h) | 6 bars | 4 of 16 (25%) |
| degen (1h) | 12 bars | 8 of 23 (35%) |
| degen (1h) | 24 bars | 17 of 25 (68%) |
| main (4h) | 3 bars | 2 of 6 |
| main (4h) | 6 bars | 10 of 11 (91%) |
| spot-perps (4h) | 6 bars | 3 of 4 |

9 of the 13 wrong 6-bar degen grades came in clusters of three or more calls with the same
bar, action and side: one move, counted many times. The sample is small (one month, one
regime); it supports the direction, not a precise number.

## Decision

1. `ai_trade_decisions.follow_hours` (1-192, optional) in `configs/assistant.yaml`: the grade
   waits that many hours whatever the bar length (`bars_to_follow`: 24 on 1h, 6 on 4h). Set
   to 24, so main and spot-perps keep their 6 bars and degen moves from 6 to 24.
2. `grade_due` still journals every `AI_DECISION_GRADED`, but the memory handed to the model
   folds calls with the same bar, action, side and verdict into one entry (`market: "BTC,
   ETH"`, `calls: 2`) and one tally count. `how_graded` says so.
3. Each position keeps `ai_banks` (persisted; old state loads as 0). The request shows
   `times_you_banked` and `realized_so_far_usd`, and the system prompt adds: calls of one bar
   decided by one market move count once; once you have banked part, let the ladder and the
   stop manage the rest unless the trend has turned.

No stop, take-profit, size or leverage value changes; code still refuses any call that adds
risk. This is paper-only AI tuning (CLAUDE.md "Daily review: grade the AI").

## Consequences

- Degen grades arrive 18 hours later than before; the first day of a run has fewer grades.
- The daily review keeps reading every graded call from the journal; only the model's memory
  is folded.
- An LLM call cannot be replayed honestly, so the effect on P&L is judged forward from the
  journal, split at the run start.
