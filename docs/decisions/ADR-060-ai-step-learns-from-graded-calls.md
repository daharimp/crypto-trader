# ADR-060: The AI step learns from its own graded calls

- **Status:** Accepted (2026-12-11, owner: "let the ai analyze and improve upon the data
  gathered from the trades"; paper only, no risk value changes)
- **Context:** ADR-059 lets a free model bank profit, tighten stops, exit, skip entries and
  approve re-entries. A free model keeps no memory between requests, so without feedback it
  repeats the same mistakes. The debate reviews already keep an outcome memory (ADR-052), but
  only for closed trades, not for the AI step's calls.
- **Decision:**
  1. Every call code allowed (acted on, or journaled in shadow mode) is kept as pending in
     the run's state (`meta.ai_pending`, at most 200) with its price, side and R.
  2. After `follow_bars` (default 6) more bars of that coin, it is graded: banking or exiting
     is right when the price then went against the old position; skip is right when the
     entry would have lost; hold and enter are right when the price went the position's way;
     a tightened stop is right when it was hit and the price ended beyond it. Moves under
     0.25R (0.5% without R) are neutral. Each grade is journaled (`AI_DECISION_GRADED`, no
     phone alert) and lands in the ops repo with the event logs.
  3. The run keeps a tally per action and the latest 8 graded calls (`meta.ai_memory`). Each
     request carries it as `your_track_record`, and the prompt tells the model to lean toward
     the kinds of call that have been right.
  4. The daily scheduled review reads the `AI_DECISION_GRADED` events, reports the AI's hit
     rate per action and bot, and proposes tuning. Tuning that changes no risk value
     (prompt, `ask_from_r`, `follow_bars`, budgets, models) may auto-merge on green CI; a
     change to stops, take-profits or sizes waits for the owner.
- **Consequences:** The grade is a short-horizon proxy: a hold graded wrong after 6 bars can
  still end as a big winner. The tally weights recent behaviour, not long-run edge, so the
  daily review judges by closed-trade results, split at `SETTINGS_CHANGED`, before tuning.
