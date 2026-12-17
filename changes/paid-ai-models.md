### Changed
- AI calls now use paid OpenRouter models first: Claude Haiku 5.5 for trade calls (decider,
  orchestrator, Moonbot), Gemini 3.5 Flash-Lite for the challenger, macro, TA analyst and
  reviews; a free model stays last as fallback (ADR-086).

### Added
- `paid_ai` daily spend cap ($1/day) with a shared ledger `data/state/ai-spend.json`; at the
  cap only free models are used (ADR-086).
