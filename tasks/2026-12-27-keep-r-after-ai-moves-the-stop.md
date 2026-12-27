# 2026-12-27: Keep asking the AI about a winner after it tightens the stop (ADR-096)

Found by the daily review of 2026-12-26.

- [x] Count the bars on which the AI was not asked (EXP-2026-042)
- [x] `ai_decisions.r_unit` ignores the moved stop when no first stop is saved
- [x] Tests in `tests/unit/test_perps_ai_decisions.py`
- [ ] After deploy: spot-perps journals an `AI_DECISION` for ZEC, with an `r_unit`, on the next 4h
      bar where it is at 1R or more
