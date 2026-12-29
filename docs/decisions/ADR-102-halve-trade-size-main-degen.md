# ADR-102: Main and degen trade at half size

- Status: accepted
- Date: 2026-12-29
- Owner decision: UD-49 (card, 2026-12-29 01:17 UTC, "Halve both bots")
- Related: ADR-054 (size range), ADR-071 (8-16%), EXP-2026-045

## Context
Main and degen each lost about a quarter of their equity in the choppy week of Dec 21-27. None of
twelve ways to adapt to the market passed on 2020-2026 data (EXP-2026-045). Smaller trades made
the drops smaller in every window, at about the same Sharpe.

## Decision
Each position posts 4-8% of equity instead of 8-16%, still picked by the setup score.

| Replay, rules only (return a year / max drop) | 8-16% | 4-8% |
|---|---|---|
| main 2020-23 | 163% / 71% | 92% / 42% |
| main 2024-26 | 106% / 80% | 71% / 51% |
| degen 2020-23 | 161% / 90% | 105% / 62% |
| degen 2024-26 | 3% / 95% | 34% / 72% |

Past data at modelled costs, not a forecast.

## Consequences
- Stops, leverage, ladder, coins and the number of trades do not change. No run is reset, and open
  trades keep the size they have.
- main-rules, main-hybrid and degen-rules read the same files and change too, so the AI is still
  graded against a copy with the same sizes. Spot-perps and the $500 twins do not change.
- Main's 30-day flip uses the smallest size, now 4%.
- The drops are still well past the 15% go-live bar.
- Undo: set the two values back with a new version and the owner's approval.
