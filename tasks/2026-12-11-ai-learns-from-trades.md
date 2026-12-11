# 2026-12-11: The AI learns from the trades it manages (ADR-060)

Owner: "And let the ai analyze and improve upon the data gathered from the trades".

- [x] Keep each allowed AI call as pending with price, side and R
- [x] Grade it after `follow_bars` bars; journal `AI_DECISION_GRADED`
- [x] Tally per action + latest 8 in the run state; send as `your_track_record`
- [x] Tests: grading per action, neutral and pending cases, refused calls, record in request
- [ ] Daily scheduled review: read the grades, report hit rates, propose tuning (trigger prompt)
