# ADR-062: The top 10 coins on main, degen and spot-perps

- **Status:** Accepted (2026-12-12, owner decisions UD-37 and UD-38, paper only)
- **Context:** On 2026-12-11 the owner asked to add XRP and DOGE to main, degen and
  spot-perps, "divide up the quantity and frequency equally" (UD-37), and chose on a card to
  apply it once each bot's open trades closed. On 2026-12-12 the owner asked for "at least 10
  trades a day ... across the top 10 in all categories" and chose "Top 10 on all three bots"
  on a card (UD-38). The bots had made about one whole trade a day in total; only 10% of hours
  since 2026-11-27 had any open, close or take-profit. top10 had been retired the day before
  (ADR-063).
- The three bots traded SOL, ETH and BTC on the `jupiter_perps` venue, which lists only those
  coins. A coin-list change needs a new run, so each run is archived first.

## Decision

- main, degen and spot-perps trade the ten coins of the retired top10 account in its decision
  order: BTC ETH BNB XRP SOL TRX HYPE ZEC DOGE LINK, on `generic_perps` (Kraken candles). The
  SOL/ETH/BTC price mints stay for the price panel; on `generic_perps` a mint is optional.
- Equal split: each coin's collateral is 3/10 of the old per-coin value, so ten full
  positions post what three did: main 10% -> 3%, degen 5% -> 1.5%, spot-perps 15% -> 4.5%.
  `max_open_positions` 3 -> 10. Stops, ladder, leverage rules, loss limits and the AI step
  are unchanged. Versions: main v13, degen v4, spot-perps v3.
- Candle requests are paced one a second per account, and the accounts start in turn after a
  bar closes (main 90 s, spot-perps 120 s, degen 150 s), as top10 did (ADR-051), to stay
  inside Kraken's public rate limit.

## Evidence (replays, simulated, not a forecast)

EXP-2026-024 (top 10-20 coins, the same trend rule): about 145 entries a month on 4h
decisions and 230 on hourly decisions with a 4h trend, against about 30 for main on three
coins; return +16% to +53% a year (4h) and +5% to +48% (hourly) at modelled costs, flat to
negative at twice the costs. Expected together: roughly 270 entries a month (~9 a day). The
rule on 1h candles (about 600 a month) lost money on every slice and was not used. Live has
run below replay rates while a steady downtrend kept the same shorts open.

## Consequences

- Merging deploys at once and a running bot refuses a changed coin list, so the pull request
  waits until every bot is flat and archived (`trader perps paper close-all` / `reset`).
- At 3% collateral main's total-size cap (400% of equity) allows five 25x positions; the
  volatility rule sizes jumpier coins (HYPE, ZEC, DOGE) well below 25x.
