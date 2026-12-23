# ADR-092: Moonbot buys a coin once per run, in any pool

- Status: accepted (paper only)
- Date: 2026-12-23
- Source: 4-hourly health check of 2026-12-23 20:25 UTC.

## Context

Moonbot never buys twice in the same pool, but one coin can trade in many pools. On 2026-12-23
both Moonbots bought coin 47MpD2Cf in five pools between 15:40 and 19:11 UTC. It filled all five
slots and 51% of the $10,000 account's equity, so one rug would hit every position at once. Three
other coins were bought three times each earlier in the run.

## Decision

1. A coin (token) is bought at most once per run, through any pool. This is the existing
   once-per-pool rule applied to the coin. A blocked buy is journaled as `SKIPPED` with reason
   `coin_already_bought`. The check runs again at the fill, because two pools can signal before
   either buy fills.
2. A restart replays the run from its start, so the rule has a start time,
   `one_buy_per_coin_from`, saved once in the account's state file. An existing run gets the time
   of its first start on this code; a new run gets its own start. Earlier buys replay as they
   happened. They still count as bought afterwards.

## Consequences

- No stop, size, slot count, take-profit or settings file changes, and no run is reset. Duplicate
  positions already open run to their own exits.
- A coin the AI skipped was not bought, so it can still be offered through another pool.
- Fewer Moonbot trades, spread over different coins.
- Research replays (`meme moonbot replay`) use the rule throughout, so they no longer match the
  live run's trades from before the start time.
- Undo: revert this commit. A replay on the old code would then buy the coins this rule skipped,
  so archive the run first.
