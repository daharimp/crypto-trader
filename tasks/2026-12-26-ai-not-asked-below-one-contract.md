# 2026-12-26: Stop asking the AI about trades that cannot open (ADR-095)

Found by the daily review of 2026-12-25.

- [x] Count the AI questions about entries below one contract (EXP-2026-041)
- [x] `risk.contract_fits`, used by `ai_decisions.questions`
- [x] Tests in `tests/unit/test_ai_skips_untradable_entries.py`
- [ ] After deploy: main-500 and degen-500 journal `OPEN_REJECTED` for ETH with no `AI_DECISION`
      for ETH on the same bar
