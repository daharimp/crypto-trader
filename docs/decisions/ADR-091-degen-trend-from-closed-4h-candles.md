# ADR-091: Degen reads its 4h trend from closed 4h candles only

- Status: proposed (paper only); merging the pull request approves it
- Date: 2026-12-23
- Source: daily reviews of 2026-12-20, 21 and 22. ADR-090 is in PR 143.

## Context

Degen and degen-500 decide every hour but take their side from 4h averages. The newest hourly
close stands in for the 4h candle that is still forming, so one hour can turn the side and the
next can turn it back. On Dec 20-22 this closed a winning SOL short for a one-hour long and
turned ETH several times; each turn cost fees and usually a loss.

## Evidence (EXP-2026-039, `research/run_exp039.py`, `research/EXP-2026-039-results.txt`)

Replays on BTC, ETH and SOL. Return a year / worst drawdown, degen:

| | 2020-10 to 2023 | 2024 to 2026-11 |
|---|---|---|
| now (forming candle counted) | 96% / 94% | -37% / 98% |
| closed 4h candles only | 161% / 90% | +3% / 95% |
| wait for 2 hourly closes | 116% / 94% | +5% / 95% |
| wait for 3 hourly closes | 154% / 90% | +3% / 95% |

- All three ways of waiting beat the current rule in both windows. Closed candles beat it in
  six of seven calendar periods (not in Oct-Dec 2020), with about 20% fewer trades.
- The production session over stored candles agrees in the three periods checked (the current
  month, and two two-month stretches picked by hand: one good, one bad for degen).
- Rejected: waiting an extra bar on main (lower return in both windows; mixed on spot-perps).
  Skipping entries with a setup score under 0.30 lost on main in both windows; alone it was
  slightly better on degen and spot-perps, but on top of closed candles it lowered degen's return
  in both windows.
- Little changes for the days that prompted this: on the stored candles ETH still turns long on
  Dec 20 and back on Dec 21, only later; the one-hour SOL flip goes away.

## Decision

- New optional top-level setting `trend_read: closed` (absent = off). The signal then ignores the
  forming 4h candle. At 00, 04, 08, 12, 16 and 20 UTC the hourly close is the 4h close, so it is
  read at once even if the exchange has not published the 4h candle. The trend averages the AI
  is shown come from the same closes.
- On for `jupiter-degen.yaml` (v9) and `degen-500.yaml` (v3), and so for their rules-only copies.

## Consequences

- A real turn is followed up to three hours later. Stops, take-profits, entries and the AI step
  still run every hour; the AI may still exit early where it has that authority.
- No stop, size, leverage, ladder or loss limit changes. The runs continue and journal
  `SETTINGS_CHANGED`.
- This does not make degen safe: its replayed drawdowns stay at 90% or more. It also would not
  have prevented the Dec 22 loss, which came from shorts stopped out in a rally.
- Limit: if an exchange published a 4h candle over an hour late, the side could fall back to
  the candle before it until it arrives. Not seen so far.
- Undo: remove the setting and raise the version.
