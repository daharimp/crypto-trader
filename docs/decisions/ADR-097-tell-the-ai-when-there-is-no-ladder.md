# ADR-097: Tell the AI when an account has no take-profit ladder

- Status: accepted (paper only)
- Date: 2026-12-28
- Source: daily scheduled review of 2026-12-27.

## Context

Every account shares one AI prompt (ADR-059, ADR-061), and it says every trade has a take-profit
ladder. The spot-perps accounts have none (UD-36). There the only automatic exits are the stop
and a change of the rule's signal, and only the AI can bank part of a trade. The facts carried
an empty `ladder_r` and no `next_tp`, which the model mostly did not notice.

## Evidence (EXP-2026-043, `research/run_exp043.py`, `research/EXP-2026-043-results.txt`)

The accounts' own journals, 2026-12-15 to 2026-12-28 00:02 UTC:

- spot-perps: 23 calls on positions at 1R or more, where the AI may bank. 8 were holds whose reason
  leaned on a ladder ("the ladder and the 765 stop manage the rest"). One more had worked out
  that there was no next TP.
- Below 1R, where only hold is allowed, 74 of 191 calls named a ladder on spot-perps and 96 of 217
  on spot-perps-500. Those had no effect.
- This counts a wrong belief. It does not show that a correct one would have earned more, and the
  model's new answers cannot be replayed on past bars.

## Decision

An account without a ladder sends one more fact, `no_ladder`, and the shared prompt says to follow
it wherever the ladder or a TP is mentioned. The note also says it is no reason to bank more
often: in EXP-2026-029 no ladder tried clearly beat having none on spot-perps.

## Consequences

- The decider, challenger and orchestrator all get the note, because they share the facts.
- The AI may bank or hold differently on spot-perps winners. What it is allowed to do is unchanged,
  and its grades will show the effect.
- Accounts with a ladder get the same facts as before and a slightly reworded prompt.
- No stop, size, leverage, ladder or loss limit changes and no run is reset.
- Undo: revert this commit.
