# ADR-080: BTC, ETH and SOL only on main, degen and their $500 twins

- Status: accepted
- Date: 2026-12-17
- Related: ADR-062/071 (coin lists, new run on a list change), ADR-075 (twins), UD-46

## Context

The owner plans to go live with about $1,000 on a US 10x venue and asked for more growth from
a small account, then for "only 3 coins since they all move off btc basically". EXP-2026-034
(PR 121) found every bigger-bet and higher-leverage variant ran a small account below one
contract, and that the worst days came from four or more correlated coins stopping out
together. EXP-2026-035 replayed each perps account's own config on BTC/ETH/SOL, with and
without a cap on open positions: three coins beat the six on main and degen ($10k and twins)
in both windows; spot-perps did better on its six; a one-at-a-time cap halved main's return.

## Decision

- Owner picked (UD-46, card 2026-12-17 04:15 UTC, "Main + degen to 3 coins, no cap"): main
  (`jupiter.yaml` v17), degen (`jupiter-degen.yaml` v7), `main-500` and `degen-500` (v2) trade
  BTC, ETH and SOL only. `max_open_positions` stays 6 and never binds. Sizes, stops,
  leverage, ladder and AI step are unchanged. Spot-perps, its twin and the Moonbots keep theirs.
- A saved session refuses a different market list, so each of the four runs is closed,
  archived and restarted before the change deploys (RUNBOOK 2i), never deleted.

## Consequences

- About 40% fewer trades on main (1.75 -> 1.02 a day in the hold replay).
- The research scripts and results stay in `research/` (EXP-2026-034/035). Replays of past
  prices, not a forecast.
