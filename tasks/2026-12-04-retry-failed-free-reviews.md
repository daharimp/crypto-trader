# 2026-12-04: Retry failed free reviews (found in the daily review of 2026-12-03)

The top10 ZEC stop-out on 2026-12-03 got no free review (provider key error on the fallback
model, plus a timeout), the third such trade in a week; failed trades were never retried.

- [x] `max_attempts` / `retry_after_minutes` settings (shipped 3 and 90; default 1 attempt)
- [x] A failed trade stays due after the wait even with its skip report; success replaces it
- [x] Tests: retried and saved, held back before the wait, stops after the last attempt,
      one attempt keeps the old behaviour, settings bounds
- [x] ADR-058, change note
