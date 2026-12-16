### Changed
- AI step (ADR-076): positions below `act_from_r` R (shipped at 1, like `ask_from_r`) are shown
  to the model for context with `may_act: false` and may only be held; take-profit, stop
  tightening and closes on them are refused. Replay EXP-2026-030: 30 such calls on Dec 14-15
  came to about -$771 against leaving the positions to their rules (paper).
