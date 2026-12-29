# 2026-12-29: Tell the AI which averages chose the side (ADR-101)

Found by the daily review of 2026-12-28.

- [x] Count sides the AI could not explain and backwards price claims (EXP-2026-044)
- [x] `rule` and `price_vs_sma*_pct` facts (`trader/perps/rule_basis.py`) and the prompt text
- [x] Tests in `tests/unit/test_perps_rule_basis.py`
- [ ] After deploy: rerun `research/run_exp044.py` on calls made since and compare the shares
