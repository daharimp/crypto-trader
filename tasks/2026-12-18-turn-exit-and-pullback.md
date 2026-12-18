# Coded turn exit, open-trade re-checks, pullback on every AI bot (ADR-089)

- Status: done
- Owner 2026-12-18 04:56 UTC "resolve this" (architecture review gaps); card 05:04 UTC "Keep it
  off, the AI handles turns"; 05:04 UTC re-assess open trades against current conditions.
- EXP-2026-037: 0 of 72 turn-exit variants beat the trend rule in both windows.
- Built `trader.perps.turn_exit` (off), `trader.perps.position_check`, guard for acting
  accounts, in-process rules-only copies, Moonbot cost-based pullback; tests in
  `tests/unit/test_perps_turns_and_pullback.py`.
- Follow-up: the daily review reports each account against its copy and any
  `AI_AUTHORITY_REVOKED`, and whether `position_check` flags preceded right or wrong closes.
