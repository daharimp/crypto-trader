# ADR-093: The wallet-follow lane skips coins in pools under $16,000

- Status: accepted (paper only)
- Date: 2026-12-24
- Source: daily scheduled review of 2026-12-23.

## Context

The wallet-follow lane (ADR-085) is about 68% below its $10,000 start. Its only pool check is that
the pool is not empty. In a small pool a copy trade moves the price against itself both ways, and a
holder's sale does the same.

## Evidence (EXP-2026-040, `research/run_exp040.py`, `research/EXP-2026-040-results.txt`)

The lane's own closed paper trades, grouped by the pool's liquidity at the buy: 729 trades opened
from 2026-12-18 02:00 to 2026-12-23, after the fake-price guard of PR 139. One more trade is left
out, because a repeated bad quote still passed that guard (coin D8Mhy3sn, a false +$1,215).

| Pool at the buy | Trades | Mean per trade | Winners | Booked |
|---|---|---|---|---|
| Under $16,000 | 348 | -6.31% | 45% | -$3,370 |
| $16,000 or more | 381 | +5.54% | 50% | +$2,144 |

- The larger pools did better in both halves of the period, and every floor from $14,000 to $20,000
  gives a mean of +3.5% to +5.6% against -0.11% for all trades.
- On Dec 20 the smaller pools did better.

What this does and does not show. Skipping small pools avoids trades that lost money in both halves.
It does not show that the lane makes money with the floor: the 95% range of the kept trades is -1.2%
to +12.2%, they lost 3.85% a trade in the first half, and without Dec 22 they average -0.97%.
Without the best wallet they booked -$121. This is six days of one paper lane, the floor was chosen
on the trades it is measured on, and the slots and wallet drops that a skipped buy would change are
not modelled.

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
