# Degen reads its trend from closed 4h candles (ADR-091)

- Status: waiting for the owner's OK (flip rule change)
- From the daily reviews of 2026-12-20 to 22: hourly flips of the 4h trend view.
- EXP-2026-039: closed candles beat the forming candle in both windows. Waiting an extra bar on
  main did not, nor did a setup-score floor on main or on top of closed candles on degen.
- Built `trend_read` in `trader.perps.params` and `session`; tests in
  `tests/unit/test_perps_trend_read.py`.
- Follow-up: after merge, compare flips per week on degen before and after `SETTINGS_CHANGED`.
