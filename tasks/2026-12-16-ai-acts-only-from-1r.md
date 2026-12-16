# 2026-12-16: AI manages a position only from 1R (ADR-076)

- [x] Replay every AI call on positions below 1R (EXP-2026-030, `research/run_exp030.py`)
- [x] `act_from_r` assistant setting; `may_act` in the payload; refuse non-hold calls below it
- [x] Prompt tells the model to hold `may_act: false` positions
- [x] Shipped at 1 in `configs/assistant.yaml`
- [x] Tests: below the line hold-only, at/over the line or off still managed, shipped setting
