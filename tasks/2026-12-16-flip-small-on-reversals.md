# 2026-12-16: Let bots flip small on reversals (owner request, ADR-077)

- [x] Replay flip-small, flat and spare variants on main, degen, spot-perps (EXP-2026-031)
- [x] `reversal_breakout_bars` setting, detector in `trader.perps.reversal`, session wiring
- [x] Reversal trades post the smallest size of the owner's range; no range fails closed
- [x] Tests: detector on/off, setting validation, journal + saved state, session flip size
- [x] Owner picked (UD-44): 180 bars on main and spot-perps; degen and twins off
