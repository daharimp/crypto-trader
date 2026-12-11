# 2026-12-11: Wire the AI into trading decisions; closer take-profits (UD-36)

Owner: "we missing the intuitive ai part ... why isnt that kicking in", "lets wire ai",
"TP1 - TP2 and TP3 in a way where we can make more frequent trades ... we need to secure gains".

- [x] EXP-2026-029 replay: ladders 4/8/12, 2/4/6, 1.5/3/5, 1/2/3, re-entry, G/F exits
- [x] Owner picked 2R/4R/6R (decision card, 2026-12-11)
- [x] `trader.perps.ai_decisions`: questions, guarded apply, budget, fallback; session + CLI
- [x] Per-account `ai_decisions` setting (act on all four), configs versioned
- [x] Tests: ask trigger, partial/full take-profit, re-entry, refused calls, tighter stop vs
      ladder, shadow, failure + budget, restart, session skip
- [ ] Owner: fix the OpenRouter Google BYOK key (or remove it) so the free models answer
- [ ] Owner (optional): one-time OpenRouter credit for 1,000 requests a day
- [ ] After ~2 weeks: compare trades before/after the SETTINGS_CHANGED line; read AI_DECISION
