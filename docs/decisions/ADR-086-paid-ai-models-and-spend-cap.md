# ADR-086: Paid AI models (Haiku + Flash-Lite) with a daily spend cap

- Status: accepted
- Date: 2026-12-17
- Related: ADR-049 (free reviews), ADR-059/061 (AI step and panel), ADR-078 (Moonbot AI),
  ADR-083 (TA analyst)

## Context

Every model call ran on free OpenRouter models. On Dec 17 every perps AI call fell through to
Nemotron 3 Ultra (free): Meta Muse Ember (free) no longer answered, and the free TA reads often
timed out or returned bad JSON on the day the bots missed the rally. Nemotron's free endpoint
also logs prompts for its provider. The owner approved (2026-12-17, "yes switch over") paid
models through the existing OpenRouter key: Claude Haiku for the trade calls and Gemini
Flash-Lite for the high-volume reads, about $15-30 a month, starting from $10 of credit.

Prices on OpenRouter (Dec 17 2026, USD per million tokens in/out): `anthropic/claude-haiku-5.5`
0.10/0.50; `google/gemini-3.5-flash-lite` 0.30/2.50 (the latest Flash-Lite).

## Decision

- Model lists in `configs/assistant.yaml`, paid first and one free model last as fallback:
  - Haiku first: decider (`ai_trade_decisions.models`, also Moonbot's list), orchestrator,
    the bear side and second judge of trade-review debates.
  - Flash-Lite first: challenger (keeps a different family from the decider, ADR-061), macro
    analyst, TA analyst, single trade reviews, bull side and judge.
  - Muse Ember free dropped.
- `paid_ai` block: a shared daily spend cap (`daily_spend_cap_usd: 1.00`, UTC day). Every
  request goes through `FreeReviewer.ask`, which asks `trader.assistant.spend.SpendGuard`:
  under the cap the full list is sent; at the cap only the `:free` models in the list; with
  none the request is skipped and the bot runs on rules, as on any AI failure. Each reply's
  cost is OpenRouter's `usage.cost`, else estimated from tokens and the configured prices
  (unlisted paid models at a conservative $3/$15), so a missing number makes the cap bite
  early, never late. Ledger `data/state/ai-spend.json` (31 days, per model), shared by every
  container through the data volume under a file lock, pushed hourly to the ops repo.
- Call budgets (`daily_call_budget`), prompts, `ask_from_r`/`act_from_r` and every risk value
  are unchanged. The AI still only acts through the same code checks.

## Consequences

- $1/day caps the month at about $30; the $10 credit lasts at least 10 days at the cap. The
  owner tops up OpenRouter credit; when it runs out, paid requests fail and OpenRouter falls to
  the free model in the list.
- Set `paid_ai.enabled: false` and restore `:free` lists to go back to free models only.
- Grading (ADR-060/083) now compares paid answers with the earlier free ones; split at the
  deploy's model change (the `model` field of each AI_DECISION / TA_READ).

## Amendment (2026-12-17 20:30 UTC): key-limit refusals fall back to free at once

The first deploy showed OpenRouter refusing every request with HTTP 403 "Key limit exceeded"
(the owner's key had a $0 per-key spend limit). OpenRouter rejects the whole request then, so
the free model in the `models` list never ran and every AI call was skipped. Now a 402, or a
403 that names a limit or credit, blocks paid models in that process for an hour: the same
call is sent again at once with only the `:free` models (without using a retry), and later
calls send only the free models until the hour passes, then paid models are tried again.
