# ADR-096: A winner keeps its R after the AI tightens its stop

- Status: accepted (paper only)
- Date: 2026-12-27
- Source: daily scheduled review of 2026-12-26.

## Context

The AI is asked about a position once it is 1R in profit (`ask_from_r`, ADR-059). The spot-perps
accounts have no take-profit ladder, so no first stop is saved and R is read from the configured
stop (ADR-060). That reading was skipped when the stop had been moved. So as soon as the AI
tightened a stop there, the position had no R: it stopped triggering questions, and a
`take_profit` on it would have been refused as "only on a winning position". The AI saw the coin
again only when another coin triggered a question.

## Evidence (EXP-2026-042, `research/run_exp042.py`, `research/EXP-2026-042-results.txt`)

The accounts' own journals, 2026-12-15 to 2026-12-27 00:02 UTC:

- spot-perps: 24 bars with a position at 1R or more after the AI had moved its stop. The AI was
  not asked on 12 of them, including all 7 bars from 2026-12-26 00:00 on, with the ZEC long at
  2.1R to 2.4R.
- spot-perps-500: the AI has not moved a stop yet, so none.
- This counts missed questions. It does not show that more answers would have earned more.

## Decision

`ai_decisions.r_unit` reads the configured stop's distance without the moved stop, so the
AI tightening a stop no longer changes R. (R still shrinks slightly as borrow fees accrue.)

## Consequences

- The spot-perps accounts ask about such a winner on every 4h bar, at most six more AI rounds a
  day per account, inside the existing call budgets and the $1 a day cap.
  On a day already near the cap (2026-12-25 reached $0.967) this brings the free models sooner.
- The AI may bank part of such a winner. Tightening further or closing it was already allowed on
  the bars it was asked. Grades of those calls are in R again instead of percent.
- One permission gets narrower: below 1R such a position may now only be held, like every other
  (ADR-076). With R unknown the AI could still have acted there. No past call is affected.
- The stop in force does not move because of this change. No stop, size, leverage, ladder or loss
  limit changes and no run is reset.
- Accounts with a ladder (main, degen, their $500 twins and main-hybrid) save the first stop and are unchanged.
- Undo: revert this commit.
