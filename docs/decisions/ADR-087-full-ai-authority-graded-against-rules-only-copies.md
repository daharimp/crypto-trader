# ADR-087: Full AI authority on main and degen, graded against rules-only copies

- Status: accepted (paper only)
- Date: 2026-12-17 (numbered ADR-086 at merge in PR 130; renumbered because PR 131 also took 086)
- Owner decision UD-47 (card, 2026-12-17 18:34 UTC, "Full authority, graded vs shadow").
  Owner, after the Dec 17 squeeze: "we need to be adaptable ... the aim is fast flips ... all
  of the above"; "I need the AI to be a partner with the research that we've done. But yes,
  the AI should have real authority." Then, 18:53 UTC: "dont go for the quick flip. when the
  trend flips like it did today. exit and reposition in a good setup look at volume rsi and
  momentum".
- Amends ADR-059 and ADR-076 for the accounts that set `ai_authority: full`. ADR-002 still
  holds: the model answers in a typed contract (`AiCall`), and only deterministic code makes
  the paper order, sizes it and places its stop. Live trading is untouched.

## Context

On Dec 17 the 3-coin runs restarted at 07:00 UTC and every bot opened shorts on BTC, ETH and
SOL from the slow 50/200 trend rule, about 5% above the Dec 16 18:00 low of a squeeze that
went on to +8% (BTC) and +12% (ETH). Stops took ETH on every bot and SOL on degen. The AI
panel's TA read called ETH long at 12:00, but the AI may act only on a trade at least 1R in
profit (ADR-076) and cannot flip or open, so it held.

EXP-2026-036 (`research/run_exp036.py`) replayed 52 fixed fast exit and flip rules on BTC, ETH
and SOL, 2020-10 to 2026-11: 49 did worse than the plain trend rule (whipsaw and fees). So a
fixed rule cannot do the adapting. Whether the AI's judgment can is only measurable forward.

## Decision

With `ai_decisions: act` and `ai_authority: full` in a perps config:

- The AI step is asked every bar, about every coin: open positions (all may be acted on,
  whatever their R), entries due, and flat coins.
- `close` works at any R (exit when the trend turns). There is no flip call.
- New call `open` (an entry coin: the other side; a flat coin: either side), applied only
  when code confirms the setup for that side (`ai_authority.setup_check`, shown to the model
  as `setup_check`): the last bar's volume at least its 20-bar average, RSI(14) 50-75 for a
  long or 25-50 for a short, and the MACD (12/26/9) histogram on that side of zero and moving
  that way. Never on a coin closed in the same bar (no quick flip). An AI exit also makes the
  rule wait for the next UTC day on that coin, as before.
- The chosen side is kept in the session's saved facts (`meta["ai_steer"]`) and overrides the
  trend rule's target until the trade it opened ends (stop, take-profit, AI exit), the rule
  comes round to the same side, or the open is refused. `AI_STEER_ENDED` journals each end.
- Code still has the last word on risk: every trade is sized by the account's own range,
  gets its stop and ladder, and passes the same risk checks; no call can widen or remove a
  stop or upsize.
- Rules-only copies `main-rules` and `degen-rules` run the same config files with the AI step
  removed at load (no drift between the copy and the account). They start fresh at $10,000.
- `ai_authority.guard`: once both equities are known, each is recorded as the baseline
  (`AI_AUTHORITY_BASELINE`). If the account's return since then falls 5 points below the
  copy's, `AI_AUTHORITY_REVOKED` is journaled and the account runs with the ADR-059/076 limits
  for the rest of the run (owner's card).

## Consequences

- More AI calls: every bar, about three coins. Main (4h) about 6 asks a day, degen (1h) about
  24, each one to three panel requests; within the 140/280 daily budgets.
- Results are judged from the journals: actual vs copy, split at the `SETTINGS_CHANGED` line
  that turned authority on. On Dec 14-15 the AI's actions below 1R cost about $770 against the
  rules (ADR-076); the copy and the guard exist so that kind of cost shows and stops.
- The free models failed (timeouts, bad JSON) on many bars on Dec 17. A failed call changes
  nothing: the rules run alone that bar.
