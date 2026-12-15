# 2026-12-15: Per-trade review facts show each trade's stop

- [x] `OPENED.stop_price`: the ladder's opening stop, or the computed stop without a ladder (ADR-068)
- [x] `trade_log.perps_trades` carries `stop_at_entry`; `build_trade_facts` adds a `stop_at_entry` block with price, distance, source and a note on what a null AI `stop_price` means
- [x] Older trades: stop estimated from `stop_loss_pct_of_collateral` (before fees), labelled as such
- [x] Tests: ladder and no-ladder stops journaled, no stop configured, facts use the journaled stop, estimate for long and short, spot and unreadable settings
