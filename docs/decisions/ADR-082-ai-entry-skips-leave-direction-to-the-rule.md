# ADR-082: AI entry skips leave the direction to the trend rule

- Status: accepted (paper only)
- Date: 2026-12-17
- Owner request: "lets fix its entry skips maybe you can use a higher model or tailored agent
  to review and fix" (thread "Fix the AI's bad entry skips").

## Context

The AI panel (ADR-059/061/070) may `skip` an entry the trend rule is about to open. From the
Dec 15 runs to Dec 17 03:20 UTC its skips were graded 10 right / 31 wrong / 7 neutral on all
six perps accounts, and 3 right / 23 wrong on the $10k bots. Reading every skip reason:

- The $10k bots' wrong skips were almost all one argument: a long (HYPE, on all three bots,
  up to 13 bars in a row) refused because the price was below its 200-bar average, "counter-
  trend" or in a "risk-off" market. The orchestrator prompt said so outright ("macro risk_off
  argues ... against new longs"). The rule takes such entries on purpose (10/30 averages while
  ranging, both directions, a stop on every trade), so the model was re-deciding the rule's
  direction with the rule's own inputs.
- The $500 twins' skips were about entry location: chasing a drop, into a bounce, thin book,
  an event hours away. Most of them (LINK shorts) saved money.

## Experiment (EXP-2026-035, `research/run_exp035.py`, `research/exp035-results.txt`)

Each run of consecutive skips (an episode, as in EXP-2026-032) scored in R under guards code
could enforce; marks Dec 16 12:00, Dec 16 20:00 and Dec 17 03:20 UTC.

| Guard | $10k bots | $500 twins |
|---|---|---|
| No AI veto at all | +1.3R at every mark | -0.6R, -0.3R, -6.3R |
| Cap at 1 / 2 skips in a row | +1.4 / +2.2R | flips: +1.6R to -4.9R |
| Breaker after a poor graded record | 0 (grades come 24h late) | 0 to -0.9R |
| Refuse skips that argue with the direction | **+1.35, +1.33, +1.40R** | **0, 0, 0** |

Only the last is better on the $10k bots at every mark and equal (no change) on the twins; it
removes 22 wrong and 1 right graded skip call, and the skips it keeps grade 9 right / 9 wrong.
Limits, from the separate review: the whole $10k gain is one HYPE-long episode on three
correlated bots (so close to one data point); the twins are unchanged because none of their
reasons argued direction, which is not proof they are protected; the price path is sampled
hourly from the journals, so stops hit inside a bar are missed and refused entries score a bit
high; and the replay cannot show how the models answer the new prompt (including the
orchestrator and challenger wording). It is a direction, not a measurement; the forward
grades decide. The replay calls the production check (`entry_review.skip_refusal`).

## Decision

1. Entry questions get their own rules in the decider's prompt (`entry_review.PROMPT`, also
   inherited by the orchestrator): hold is the default; the longer trend, the 200-bar average,
   "counter-trend" and the macro regime are not reasons; a skip names `skip_basis`
   (`entry_location`, `event`, `liquidity`, or `trend`, which is refused). The orchestrator no
   longer says risk-off argues against new longs; the challenger rates a direction-based skip
   as a decisive objection.
2. Code refuses a skip whose basis is `trend`, or whose reason argues with the side by the
   words the replay used (`entry_review.AGAINST_DIRECTION`, side-aware: "downtrend" supports a
   short; "a counter-trend bounce" or "below SMA200, chases a drop" on a short are location
   and stand). An unknown `skip_basis` is read as none, so one odd word never voids the rest
   of the answer. A refused skip is journaled (`AI_DECISION`, `refused`) and the rule enters, exactly
   as without the AI. `skip_basis` is journaled for the daily review.
3. No cap on consecutive skips and no breaker: both flipped sign or did nothing.
4. No model change. The models did what the prompt told them; a stronger model is a separate
   choice that would spend the owner's OpenRouter credit, so it waits for the owner.

## Consequences

- Paper-only prompt and refusal logic; no stop, size, leverage or take-profit value changes.
- Fewer skipped entries on the $10k bots, so more trades (the owner wants more trades).
- Review after a few days: skip hit rate per bot and per `skip_basis`, and how often skips
  are refused. If models dodge the words, the refusal regex can be widened.
- Undo: revert this ADR's commit; nothing in the settings files changes.
