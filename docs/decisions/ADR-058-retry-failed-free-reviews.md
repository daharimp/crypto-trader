# ADR-058: A failed free review is tried again on a later pass

- **Status:** Accepted (2026-12-04, daily scheduled review; a reliability fix to the review
  assistant, no trading or risk value changes)
- **Context:** Three of the last five closed paper trades have no free review: top10 DOGE
  (2026-11-27), top10 ZEC (2026-12-01) and top10 ZEC (2026-12-03). After ADR-057 the reasons are
  visible: the fallback model's provider answered `HTTP 400 ... API key not valid` and the other
  side timed out (`504`). These are outages of a free provider, not bad trades, yet the watcher
  marks every attempted trade done, writes a "skipped" report, and never asks again, so one bad
  hour leaves the trade unreviewed for good.
- **Decision:**
  1. Two settings in `free_trade_reviews` (`configs/assistant.yaml`): `max_attempts` (1-5,
     shipped 3) and `retry_after_minutes` (10-720, shipped 90). The default of 1 attempt keeps
     the old behaviour for older files.
  2. When a review (debate and its ADR-057 fallback, or a single review) gives no answer and
     attempts are left, the trade leaves `free_done` and is recorded in the cursor's
     `free_failed` with its attempt count and time. Once the wait is over it is due again even
     though its skip report exists; a success replaces that report. After the last attempt it
     is done for good, as before. The phone alert says when the next try comes.
  3. Retries go through the same daily budget and rationing as any due trade, and the
     48-hour lookback still applies, so a trade older than that is not retried.
- **Consequences:** a trade can cost up to 3 times its requests on a bad day; the daily cap
  (45) still bounds the total, and failed requests already counted. Trades marked done before
  this change are not retried. Reviews remain advice only: nothing here edits a setting or
  places an order.
