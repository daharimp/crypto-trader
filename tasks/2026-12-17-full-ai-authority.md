# Full AI authority graded against rules-only copies (ADR-086)

- Status: done
- Owner decision UD-47 (2026-12-17 18:34 UTC); thread "Find why bots missed today's rally".
- EXP-2026-036 first (fixed fast exit/flip rules: 49 of 52 worse than the trend rule).
- Built `trader.perps.ai_authority`, `open` call with a code-checked setup (volume, RSI, momentum), no quick flips,, flat-coin questions, steer state,
  rules-only copies and the 5-point guard; tests in `tests/unit/test_perps_ai_authority.py`.
- Follow-up: the daily review compares each account with its copy from the SETTINGS_CHANGED
  line, and reports flip/open hit rates.
