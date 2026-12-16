### Added
- Paper perps accounts can flip small when a coin breaks out against its trend (ADR-077):
  `reversal_breakout_bars` in a perps config (30..360 4h closes; absent = off). The flip posts
  the smallest size of the account's range, journals `REVERSAL_ON`/`REVERSAL_OFF`, and goes
  back to the trend side when the bounce fails. Off on every account.
- `research/run_exp031.py` and `research/EXP-2026-031-results.txt`: replay of reversal
  flips on main, degen and spot-perps.
