# ADR-071: Rug scout keeps Moonbot's rug-wallet list fresh

- Status: accepted
- Date: 2026-12-15
- Related: ADR-066 (recorder), ADR-069 (Moonbot), ADR-070 (entry score)

## Context

The owner approved a "rug and scam scout" for Moonbot (2026-12-15) and asked that it extend the
existing rug-wallet tracking rather than duplicate it. Before this change the list held only
creators and RugCheck "insider" holders of coins that rugged, learned from RugCheck reads at 1
and 30 minutes. A coin that rugged hours later was caught by Moonbot's own liquidity check, but
nobody re-read who held or sold it at that moment.

X reports of rugs would need the paid X API (ADR-070); the owner has not chosen a paid social
source, so the scout uses free RugCheck and GeckoTerminal data only.

## Decision

- The recorder watches every tracked pool: liquidity below `rug_liquidity_fraction` of its
  peak, or missing from DexScreener `rug_missing_snapshots` times in a row, writes one
  `RUG_DETECTED` event. Right after, it reads RugCheck and the pool's latest trades again
  (`check: "rug"`), retrying up to `rug_read_attempts` times.
- RugCheck is also re-read at 6 and 23 hours (`safety_at_min`) to catch slow rugs and late
  insider data.
- `ScamBook` keeps why each wallet was flagged: `creator`, `insider`, and the new
  `early_dumper` (bought within `scam_early_min` of launch and sold at least
  `scam_min_dump_usd` of a coin that rugged). Ties learned after the rug count too.
- Moonbot marks a coin rugged on `RUG_DETECTED`; its summary counts flagged wallets by reason
  and rugged coins.

## Consequences

- The same rule as before decides a skip: a coin whose creator or top holder is flagged.
- An early flipper who sold before a rug can be flagged; the cost is a skipped coin, which suits
  a paper bot whose bigger risk is buying a rug.
- More RugCheck and GeckoTerminal reads (about one extra pair per rug, two more RugCheck reads
  per coin), inside the existing rate gaps.

## Update 2026-12-15: rugged pools free their slot

The first hours after deploy showed the recorder full at its 300-pool cap and skipping new
coins (124 in a few hours), while rugged coins kept their slot for the whole 24-hour window. A
rugged pool now stops being tracked `rug_keep_min` (30) minutes after the rug, once its
post-rug reads are done; its `POOL_DONE` carries `reason: rugged`.
