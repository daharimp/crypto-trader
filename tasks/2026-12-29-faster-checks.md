# Catch trades between the 4-hour checks (EXP-2026-046)

- Status: research done; no bot change
- Owner, 2026-12-29 01:24 UTC: "we're missing trades by having a 4 hour gap".
- Fifteen faster variants on main and ten each on degen and spot-perps: none passed
  (`research/EXP-2026-046-results.txt`). Re-reading the 4h rule more often lost more the faster it went.
- Server logs Dec 17-29: main held a position 87% of the time, its rules-only copy 95%. One
  position per coin, held until a stop or a turn, is what limits the number of trades.
- Before any live perps: stops and take-profits must rest on the exchange. Paper reads them from the
  finished candle, up to 4 hours later on main, and fills at the stop price.
