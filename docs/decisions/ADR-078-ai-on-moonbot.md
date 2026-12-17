# ADR-078: AI decisions on Moonbot and its $500 twin

- Status: accepted
- Date: 2026-12-16
- Related: ADR-059/060 (perps AI step and grading), ADR-069/070/071 (Moonbot), ADR-075 (twins)

## Context

The owner asked (2026-12-16) that the AI act on the meme coin bots too. By then both Moonbot
runs had closed 6 trades: 4 time stops (+$202 on the $10k run) and 2 rugs (-$1,918), both on
thin pools (under $100k liquidity) that rugged 35-108 minutes after the buy. The AI's job is
to help exit early on warning signs and to veto doubtful buys.

## Decision

- `trader.meme.ai`: a free model (the `ai_trade_decisions` models, one model, no panel, to fit
  the free daily quota) reviews every open position at most every `every_min` minutes (30 on
  the $10k run, 60 on the twin) and each buy just before it fills.
- Allowed calls: `close` and `take_profit` (fill at the next snapshot, no lookahead),
  `tighten_stop` (only up, and at least 3% under the price), and `skip` on a buy. Code refuses
  everything else: no buys the rules did not pick, no sizing, no widening or removing a stop.
  Any failure, a used-up budget or `shadow` mode leaves the rules alone.
- Every answer is saved in a ledger under the event that asked. Moonbot rebuilds its run by
  replaying recorder events, and the replay applies the saved answers at the same events
  without asking, so a restart reaches the same state.
- Each call is graded `grade_min` (60) minutes later from the coin's snapshots (5% move, a rug
  counts as -100%) and the model sees its own record. The journal has `AI_DECISION` and
  `AI_DECISION_GRADED` lines like the perps bots; the summary counts applied calls by action.
- Settings live in `configs/assistant.yaml` (`meme_ai_decisions`), not in the Moonbot settings,
  so turning the AI on does not change the settings version and does not restart either run.

## Consequences

- Budgets: 110 requests a day for the $10k run, 40 for the twin; with the perps budgets and the
  trade reviews, about 995 of the 1,000 free requests a day.
- No risk value changes. Whether the AI helps is measured by the daily review from the grades.

## Amendment 2026-12-17: grading a tightened stop

The first three hours of grades (daily review of 2026-12-17) called three of five Moonbot
`tighten_stop` calls "wrong" because the coin rose 5% or more afterwards, although none of those
stops was reached, so they cost nothing. The model sees that record, so it would learn not to
protect gains. A tightened stop is now graded the way the perps bots grade it
(`trader/perps/ai_lessons.py`): neutral if the lowest price since the call stayed above the new
stop; once reached, right if the price is still at or below the stop at grading time (or the
coin rugged) and wrong if it recovered 5% or more above the asking price. Grading only; no
call, stop or size changes.
