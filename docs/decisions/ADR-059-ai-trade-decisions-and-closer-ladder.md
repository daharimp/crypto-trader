# ADR-059: An AI step manages exits and re-entries; take-profits move to 2R/4R/6R

- **Status:** Accepted (2026-12-11, owner decision UD-36, paper only)
- **Context:** The owner asked why winning positions stay open, profits are not banked and the
  bots do not get into more trades, and why "the intuitive AI part" does not kick in. Until
  now every trading decision was rule-only (trend signal, 30% stop, TP ladder at 4/8/12R); the
  free models only reviewed trades after they closed (ADR-049, ADR-052). The owner then said
  "lets wire ai" and called the 4/8/12R ladder unacceptable ("we need to secure gains").
  EXP-2026-029 (research/EXP-2026-029-results.txt) replayed the four perps accounts with
  closer ladders, automatic re-entry after a win, and two rule stand-ins for AI exits. Closer
  ladders raised the win rate and trade count a little and lowered the return in most cells;
  the owner picked 2R/4R/6R from that table as the smallest cost.
- **Decision:**
  1. `trader.perps.ai_decisions`: once per new bar, before the signal moves anything, a free
     OpenRouter model (same key and models as the reviews) is asked about the account when a
     position is `ask_from_r` R in profit, an entry is due, or a coin that closed a winner
     today could re-enter. Per coin it may answer hold, take_profit (10-100% of what is left),
     tighten_stop, close, skip (an entry) or enter (a re-entry after a winning exit, which
     otherwise waits for the next UTC day).
  2. Deterministic code checks every call and applies only what lowers or keeps risk: a
     take-profit only on a winner, a stop only tighter and at least 0.2% from the price,
     re-entry only in the direction the rule already wants, no opens, no sizing, no ladder
     changes. Refused calls are journaled with the reason (`AI_DECISION`).
  3. Per account switch `ai_decisions: act | shadow` in its perps settings file (absent =
     off). It changes the run through the settings version, so the run records it
     (`SETTINGS_CHANGED`, ADR-056); no reset. All four accounts are set to `act`.
  4. Any failure (no key, outage, bad answer, daily budget used) journals
     `AI_DECISION_SKIPPED` and the bar runs on the rules alone. Budgets live in
     `configs/assistant.yaml` (`ai_trade_decisions.daily_call_budget`: main 6, degen 12,
     spot-perps 6, top10 12); the review budget drops from 45 to 14 so both fit the free
     account's 50 requests a day.
  5. main, degen and top10 move to TP1 2R / TP2 4R / TP3 6R closing 25/25/50 (stop moves
     after each TP as before). spot-perps keeps no ladder: in EXP-2026-029 a ladder cut its
     development-period return from 83% to 30-37% a year.
- **Consequences:** An open position already past 2R or 4R fills those steps at the level
  price on its next bar. An LLM's calls cannot be replayed honestly (it has seen the history,
  and 50 requests a day cannot cover six years of bars), so the AI step is judged forward:
  compare trades before and after the `SETTINGS_CHANGED` line, and read `AI_DECISION` events
  for calls that helped or hurt. The rule stand-ins in EXP-2026-029 suggest early exits are
  more likely to cost return than add it; switch an account to `shadow` or remove the key
  to return to rules only.
- **Models (same day):** the owner has no Google key on OpenRouter, so the "API key not valid"
  400s came from the upstream provider of `google/gemma-4-31b-it:free` (Google-style body).
  Gemma is dropped everywhere. Meta Muse Ember 1.1 (free since 2026-12-09) leads the AI step
  and the reviews: its 1.0 version scores 110.7 on gradually.ai's index (rank 19 of 122)
  against Nemotron 3 Ultra's 67.2 (rank 89), ahead on reasoning and finance. Nemotron 3 Ultra
  and Nemotron 3.5 Super VL are the fallbacks; the bear side of a debate starts on Nemotron so
  the two sides stay independent. Provider error bodies are kept to 800 characters (was 300,
  which cut off the provider's name) and failure reasons to 900.
