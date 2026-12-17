# 2026-12-17: Fix the AI's bad entry skips (owner request, ADR-082)

- [x] Read every graded skip since Dec 15; most wrong ones argued with the rule's direction
- [x] EXP-2026-035: replay guards on the graded history (caps, no veto, breaker, direction)
- [x] Entry rules in the prompt with `skip_basis`; code refuses direction-based skips; tests
- [ ] Review skip grades per bot and per `skip_basis` after a few days (daily review)
