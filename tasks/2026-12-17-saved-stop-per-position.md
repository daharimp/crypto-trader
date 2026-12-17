# 2026-12-17: Saved state shows every position's stop

The 22:34 UTC intel report read spot-perps and spot-perps-500 state and saw no stop on open
positions. The stop was there: accounts without a take-profit ladder work it out from
`stop_loss_pct_of_collateral` each bar (spot-perps closed ETH on `STOP_LOSS` at 16:00 UTC),
but only ladder accounts write it to `initial_stop`. The health check only looked at the
config, so it could not see a single position without a stop.

- [x] Write each position's live stop as `stop_price` in saved state (read-only, never loaded)
- [x] Dashboard falls back to `stop_price`
- [x] Health check: critical per position saved without a stop; warn for older state
- [x] Tests for no-ladder, no-stop and ladder accounts
