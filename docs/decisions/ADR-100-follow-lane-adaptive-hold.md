# ADR-100: The follow lane holds a coin past 30 minutes while it keeps up

- Status: accepted (paper only)
- Date: 2026-12-29
- Source: UD-48, owner's card, 2026-12-29 00:42 UTC: "Turn on the adaptive hold", after "adapt",
  "based on factors" (00:40 UTC).

## Context

The hold study (ADR-099) scored 30 past sales at the 30-minute limit (UD-40). Fifteen more minutes
gained 31% of the original buy on average (95% interval 15% to 45%); one coin rugged. Quiet and
moving coins did about the same. Holding after a followed wallet sold did not show a gain.

## Decision

1. At 30 minutes the lane keeps the coin and journals `HOLD_EXTENDED`. It sells at 45 minutes
   (`time_stop`), or sooner when the price is 10% below its high since minute 30 (`hold_price`) or
   the pool is 20% below its size at minute 30 (`hold_pool`).
2. Every other exit stays on: the 30% stop, the take-profits, the rug exit, the unpriced exit, and
   selling when a followed wallet sells.
3. The rule has a start time, `adaptive_hold_from`, saved once in the lane's state file (as in
   ADR-093), because a restart replays the run. The settings `version` stays 1: a change would
   archive and restart the run, and the owner chose no reset.
4. The hold study also follows `hold_price` and `hold_pool` sales, so the two checks get graded.
   Sales after an adaptive hold form their own groups (`extended/...`), with the price at minute 30
   as `limit_x`.

## Consequences

- A coin can use a slot for 15 minutes longer, so a few more buys may be skipped.
- The evidence is thin: 30 trades over 11 days. The price and pool checks fired once in them and
  avoided no rug, so the gain, if it lasts, comes from the extra time. A rug in the extra time can
  cost more than the original buy when the coin was up.
- Top-holder behaviour is not a factor yet; the study started recording it on 2026-12-29.
- Undo: archive the run first, then revert. The old code would replay held-on trades as 30-minute
  sales.
