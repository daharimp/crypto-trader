### Added
- ADR-079 (owner decision UD-45): `risk.take_profit_1_chart_max_r` places TP1 just in front of
  the nearest confirmed 4h swing level (1R up to the setting, else TP1's R value), and
  `risk.breakeven_at_r` moves the stop to entry, fees covered, once a trade is that far in
  profit (`STOP_TO_BREAKEVEN`). Both optional, off when absent.
- EXP-2026-033 replay (`research/run_exp033.py`, results file) of 15 exit rules.

### Changed
- `jupiter.yaml` v16: chart TP1 up to 2.1R. `jupiter-degen.yaml` v6: breakeven at 1.5R.
