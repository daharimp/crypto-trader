# ADR-068: Journal the stop a position opens with and show it to the trade reviewers

- Status: accepted (paper only)
- Date: 2026-12-15
- Found by: the daily scheduled review of 2026-12-14

## Context

Every perps position opens with a stop (ADR-042; 30% of collateral on main and degen, 6% on
spot-perps). The engine keeps it on the position (`initial_stop` with a ladder) or computes
it each bar (`stop_price()` without one), but no event ever wrote it down. The only stop
prices in the journal were the ones the AI moved (`AI_DECISION` with `tighten_stop`); every
other `AI_DECISION` carries `stop_price: null`, meaning "no change".

The per-trade fact pack (`trade_review.build_trade_facts`) therefore had no stop at all, and
the free reviewers read the nulls as "no stop". Of the 21 per-trade reviews written
2026-12-10 to 12-14, 14 said the stop was missing or null, and 11 of those marked the trade
as not following the rules, usually grading it "poor". The owner's rule that every trade has
a stop was never broken.

## Decision

- `OPENED` journals `stop_price` (six significant digits, ADR-065): `initial_stop` when the
  account has a ladder, else `stop_price()` at the moment of opening. No field when no stop is
  configured (only reachable from test code).
- `trade_log.perps_trades` carries it as `stop_at_entry`.
- `build_trade_facts` adds a `stop_at_entry` block: price, distance from entry in %, its
  source, and a note that a null `stop_price` on an AI event means the stop did not change.
  Trades opened before this change get the stop estimated from
  `stop_loss_pct_of_collateral` (fees left out), labelled "estimated".

Checked against the ops-repo event logs: all 17 closed perps trades in them get a stop. For
the four stop-outs since 2026-12-12 whose stop had not been moved, the estimate sat 0.16 to
0.18% of price from the real stop fill, which is the fees the estimate leaves out.

## Consequences

- Reviewers see the stop every trade had and how far it was from the entry.
- No risk value, stop, size, leverage, order or live path changes. Paper only.
