# ADR-106: The owner switches each bot's AI mode at any time

- Status: accepted (paper only)
- Date: 2026-12-29
- Source: owner, 2026-12-29 01:38 UTC: "Well this is nuanced based on trading stategy should
  always have the option to go full ai authority or not".

## Context

What the AI may do was fixed by each account's config, and the 5-point pull-back (ADR-087,
ADR-089, UD-47) lasted for the rest of the run. Main and degen have been pulled back since
2026-12-18, yet their start alert still said "full authority". Lifting a pull-back needed a reset.

## Decision

Telegram `/ai` lists every account's true mode, any pull-back and the gap to its rules-only copy.
`/ai <bot|all> <mode>` sets it for main, degen, spot-perps, their $500 twins and main-hybrid:

| Mode | Runs as | The AI may |
|---|---|---|
| `rules` | `ai_decisions: shadow` | nothing; it is asked and graded |
| `limited` | `act`, no authority | act from the R threshold up, skip, re-enter (ADR-059/076) |
| `exits` | `act`, `ai_authority: exits` | close, bank, tighten at any R; skip a due entry |
| `full` | `act`, `ai_authority: full` | the same, plus open on a confirmed setup and re-enter |

1. **No choice, no change.** Without a command an account runs its config and keeps an existing
   pull-back. `limited` is what most accounts run today, so it can always be picked again.
2. **Storage.** The Telegram service writes `ai: {mode, id, at}` into
   `data/approvals/settings/<account>.json` (atomic; only the configured chat). The bot reads it
   at its next cycle with a new bar, keeps it in the state (`meta.ai_mode`), journals
   `AI_MODE_CHANGED` (old, new, who, time) and alerts. It reports its true mode in
   `data/approvals/ai/<account>.json`, the only folder the Telegram service can see.
3. **The guard stays.** A change of mode, or a command that lifts a pull-back, clears the old
   comparison; the next bar that both runs share is the new baseline. Asking for the mode already
   running resets nothing. When the guard fires, `full` drops to `limited`, `exits` and `limited`
   to `rules`, and the alert gives the command that turns it back on. Each command has its own
   id, so the stored choice does not undo a pull-back; only a new command does. A command sent
   before the pull-back may only restrict: `rules` always applies, `exits` and `limited` only when
   the AI was pulled back from `full`.
4. **A choice made on a card (UD-51).** Owner, 2026-12-29 01:39:36 UTC, "Which AI mode should
   main and degen start in with the new switch?": "Full authority". `configs/ai_modes.yaml` ships
   it for those two. An entry is one command given at its `approved_at`: journaled with its
   `ref`, applied once, and only if it is newer than the last command taken up and than the
   stored `/ai` command. So a later command wins and a later pull-back sticks. A missing,
   malformed or future-dated entry changes nothing.
5. **Fixed in every mode.** Code sizes every trade, every position has a stop, no call widens or
   removes one, no quick flip, `setup_check` for opens, and main-hybrid's entries wait for
   approval. The rules-only copies never read a choice.
6. The start alert, `trader perps paper status` and the dashboard show the run's true mode.

## Consequences

- `exits` asks on every bar with an open position, `full` on every bar, so both use more of the
  daily AI budget than `limited`. Past the budget the rules run alone, as before.
- Leaving `full` drops a side the AI chose against the rule: the rule closes that trade on the
  next bar, as a pull-back always did.
- On the first bar after the deploy main and degen go from `limited` (pulled back) to `full`, with
  a new baseline. The other accounts do not change.
- A choice outlives `perps paper reset`: the new run takes it up on its first bar.
- No stop, size, leverage or ladder value changes, and no run is reset.
- Undo: revert this commit; accounts return to their config's mode, and one that was pulled back
  before a later command is no longer pulled back.
