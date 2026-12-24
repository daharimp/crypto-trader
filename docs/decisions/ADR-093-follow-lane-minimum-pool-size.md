# ADR-093: The wallet-follow lane skips coins in pools under $16,000

- Status: accepted (paper only)
- Date: 2026-12-24
- Source: daily scheduled review of 2026-12-23.

## Context

The wallet-follow lane (ADR-085) is about 68% below its $10,000 start. Its only pool check is that
the pool is not empty. In a small pool a copy trade moves the price against itself both ways, and a
holder's sale does the same.

## Evidence (EXP-2026-040, `research/run_exp040.py`, `research/EXP-2026-040-results.txt`)

The lane's own closed paper trades, grouped by the pool's liquidity at the buy. Only the 730 trades
opened from 2026-12-18 02:00 to 2026-12-23 count, because fake prices were still booked before.

| Pool at the buy | Trades | Mean per trade | Winners | Booked |
|---|---|---|---|---|
| Under $16,000 | 348 | -6.31% | 45% | -$3,370 |
| $16,000 or more | 382 | +7.56% | 50% | +$3,359 |

- The gap has the same sign in both halves of the period, and every floor from $14,000 to $20,000
  gives a mean of +5% to +8% against +0.95% for all trades.
- On Dec 20 the smaller pools did better, and on Dec 23 the two groups were about equal.

Limits. This is six days of one paper lane. The floor was chosen on the same trades it is measured
on. Without its five best trades the kept group averages +2.98%, and its 95% range runs from +0.2%
to +15.4%, so the lane may still lose money with the floor. The slots and wallet drops that a
skipped buy would change are not modelled.

## Decision

1. A coin whose pool holds less than `filters.min_liquidity_usd` (16,000) at the price the lane
   would buy on is skipped for the run and journaled as `SKIPPED`, reason `small_pool`.
2. A restart replays the run, so the floor has a start time, `min_liquidity_from`, saved once in
   the lane's state file, as in ADR-092. An existing run gets the time of its first start on this
   code. Earlier buys replay as they happened.
3. The value is a code default and the settings `version` stays 1, as with `max_tick_jump_x`,
   because a version change archives and restarts the run.

## Consequences

- About half as many follow trades. No stop, size, slot count, take-profit or time limit changes,
  and no run is reset. Open positions run to their own exits.
- Review after a week: mean return per trade since the start time, and what the skipped coins did.
- Undo: revert this commit. The old code would then buy the coins this rule skipped when it
  replays the run, so archive the run first.
