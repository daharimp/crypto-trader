# 2026-12-28: Tell the AI when an account has no take-profit ladder (ADR-097)

Found by the daily review of 2026-12-27.

- [x] Count the calls that leaned on a ladder the account does not have (EXP-2026-043)
- [x] `ai_decisions.payload` sends `no_ladder` for accounts without one; the prompt points to it
- [x] Tests in `tests/unit/test_perps_ai_decisions.py`
- [ ] After deploy: new spot-perps `AI_DECISION` reasons no longer name a ladder
