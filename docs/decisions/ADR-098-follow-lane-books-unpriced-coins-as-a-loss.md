# ADR-098: The follow lane books a coin that lost its price as a full loss

- Status: accepted (paper only)
- Date: 2026-12-28
- Source: owner's card, 2026-12-28 23:28 UTC: "Book as a full loss".

## Context

The follow lane (ADR-085) acts only when a price arrives. ADR-094 keeps the watch asking for the
coins the lane holds, but two coins bought on Dec 17 (DnULrLmZ and BKxkxeDg) have had no usable
price since: no SOL or stablecoin pair comes back for them. They probably cannot be sold. They
still counted in the lane's equity at their old price ($432 on Dec 25) and held two of its five slots.

## Decision

1. A held coin without a price for `filters.unpriced_close_min` (30) minutes is closed at zero and
   journaled as `CLOSED`, reason `unpriced`. Profit already banked on it is kept.
2. Only minutes in which the feed priced other coins count, with gaps over 60 seconds counted as
   60. A feed outage or a restart therefore does not close anything.
3. No price is not the same as no price movement (owner, 2026-12-28 23:39 UTC). A coin that only
   trades flat, for example while holders wait out early sellers, still gets a quote every 20
   seconds, and each quote starts the count again. A pulled pool that still has a quote closes as
   `rug`, as before.
4. A restart replays the run, so the rule has a start time, `unpriced_from`, saved once in the
   lane's state file, as in ADR-093. The past replays as it happened.
5. The value is a code default and the settings `version` stays 1, because a version change
   archives and restarts the run.

## Consequences

- The two coins close after 30 minutes of working feed from the deploy, unless a price arrives. They cost
  $331; equity drops by their old value and two slots open.
- The loss counts toward dropping the wallet that led the trade, like any other loss.
- No stop, size, slot count, take-profit or time limit changes, and no run is reset.
- Zero is the cautious value. If a coin's price returns later, the loss stays booked.
- Undo: revert this commit. The old code would then replay the two positions as open, so archive
  the run first.
