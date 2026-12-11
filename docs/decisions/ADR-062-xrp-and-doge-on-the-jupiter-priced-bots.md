# ADR-062: XRP and DOGE on main, degen and spot-perps

- **Status:** Accepted (2026-12-11, owner decision UD-37, paper only)
- **Context:** The owner asked to add XRP and DOGE to main, degen and spot-perps and to
  "divide up the quantity and frequency equally". The three bots traded SOL, ETH and BTC on
  the `jupiter_perps` venue, which lists only those three coins. A coin-list change needs a
  new run, so the open runs must be archived first. On a card the owner chose "Add after open
  trades bank": the change ships only once each bot's current trades have closed.

## Decision

- The three configs move to the `generic_perps` venue (Kraken candles, as top10 uses) and list
  SOL, ETH, BTC, XRP, DOGE. The SOL/ETH/BTC price mints stay; on `generic_perps` a mint is now
  optional and only feeds the price panel (it was refused before).
- Equal split: each coin's collateral is 3/5 of today's per-coin value, so five full
  positions use the same total collateral as three did before:
  main 10% -> 6%, degen 5% -> 3%, spot-perps 15% -> 9%. `max_open_positions` 3 -> 5.
  Every coin is checked on every bar, so the frequency per coin is equal.
- Versions: main v13, degen v4, spot-perps v3. Stops, ladder, leverage rules, daily loss
  limits and the AI step are unchanged.

## Consequences

- Merging deploys at once, and a running bot refuses a changed coin list
  (`SessionStateError`). So the pull request stays a draft until every bot is flat and its
  run is archived (`trader perps paper reset --reason ...`); then it is merged and each bot
  starts a new run.
- At 6% collateral the main bot's total-size cap (400% of equity) now allows two 25x
  positions instead of one; a third is still refused.
- XRP and DOGE are lower-priced, jumpier coins; the volatility-based leverage rule sizes them
  down on its own. No replay was run for these two coins on these bots (2024-2026 is a burned
  validation set); judge them forward from the event logs, split at the new run.
