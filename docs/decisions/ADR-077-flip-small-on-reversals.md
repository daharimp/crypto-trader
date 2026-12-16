# ADR-077: Flip small when a coin breaks out against its trend

- Status: accepted (paper only); off on every account until the owner picks where
- Date: 2026-12-16
- Asked by: the owner, 2026-12-16 ("it shouldn't always stay short when an opportunity to
  adapt and swing the opposite way appears; hedge small and do that if it makes sense")

## Context

A coin changes side only when the shared trend rule (ADR-044: 50/200 averages on 4h candles,
10/30 while ranging) flips. In a long downtrend every bot stays short through each bounce.

A long and a short on the same coin in one account is not a hedge on the venues we would go
live on (Kraken, Hyperliquid one-way mode): they net to a smaller short. So "hedge small" was
offered as three shapes; the owner picked (card, 2026-12-16 16:22 UTC) **flip small, then
rejoin the trend**: close the trend position, hold a small opposite position with the usual
stop and ladder, and go back to the trend side when the bounce fails.

## Replay (EXP-2026-031, `research/run_exp031.py`, `research/EXP-2026-031-results.txt`)

Six live coins, live v14 settings, trend trades 12% of equity, reversal trades 6% or 12%,
dev 2020-10..2024 and hold 2024..2026-11. Excerpt (%/yr; flip at 6%):

| account | window | trend only | 5-day breakout | 10-day | 20-day | 30-day |
|---|---|---|---|---|---|---|
| main | dev | 84.8 | -26.4 | 57.9 | 55.7 | 78.5 |
| main | hold | 134.8 | 41.1 | 66.8 | 178.5 | 198.0 |
| spot-perps | dev | 70.9 | 21.9 | 56.5 | 63.2 | 68.8 |
| spot-perps | hold | 70.2 | 30.4 | 51.4 | 70.7 | 76.4 |
| degen | dev | 8.2 | -62.8 | 18.1 | 2.0 | 0.5 |
| degen | hold | -47.8 | -57.9 | -72.6 | -49.6 | -44.5 |

Fast reversal triggers (5-10 day breakouts, a 10/30 cross) lost on every account in both
windows; flipping at full size was worse than at half; exiting without flipping ("flat") cost
less but still cost. Only 20-30 day breakouts came out near even: slightly worse in dev,
better in hold, about five flips a year per account. 2024-26 has been looked at by many
experiments, so the hold gain is weak evidence.

## Decision

- `reversal_breakout_bars` (top level of a perps config, 30..360, absent = off): the number of
  trend-timeframe (4h) closes a breakout is measured against. `trader.perps.reversal`
  switches a coin's reversal on when the close breaks that extreme against the trend, and off
  when the close crosses back through the extreme of half as many closes, or when the trend
  rule agrees. The state lives in the session's saved facts (`reversals`), so restarts keep it,
  and every change is journaled as `REVERSAL_ON` / `REVERSAL_OFF`.
- A reversal trade posts the account's **smallest** approved size
  (`min_collateral_per_position_pct`, 8% of equity against up to 16% on the $10k bots): no new
  risk value. An account without a size range refuses the setting (fails closed).
- Stop, ladder, leverage rule, daily limit and the AI step apply unchanged. The AI step may
  still skip the flip's entry; the trend position still closes.
- Shipped off everywhere; the owner picks which bots and the length (recommended: 180 bars,
  30 days, on main and spot-perps; degen lost in every cell).
