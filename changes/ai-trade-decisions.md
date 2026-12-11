### Added
- AI step in every paper perps account (ADR-059): a free model may bank profit, tighten a
  stop, exit early, skip an entry or allow a re-entry after a winning exit; code applies only
  risk-lowering calls and falls back to the rules on any failure. Per-account
  `ai_decisions: act | shadow`, budgets in `configs/assistant.yaml`.
- EXP-2026-029: closer take-profit ladders, re-entry after a win and rule stand-ins for AI
  exits replayed on all four perps accounts.

### Changed
- main, degen and top10 take profits at 2R / 4R / 6R instead of 4R / 8R / 12R (UD-36).
- Free trade reviews: daily budget 45 -> 14 to share the free requests with the AI step.
