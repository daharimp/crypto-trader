# ADR-064: The perps day starts from the bar's close, not its worst price

- Status: accepted (paper only)
- Date: 2026-12-13
- Found by: the daily scheduled review of 2026-12-12

## Context

`PaperPerpsAccount.mark()` receives, for every open position, the bar's adverse extreme
(the high for a short, the low for a long) so that stops are checked against the worst
price the bar reached. The same call rolls the UTC day, and it computed
`day_start_equity_usd` from those adverse marks. The equity log, the dashboard and
`check_day_loss()` all value the account at the bar's close.

So every new day started from an equity that assumed every position sat at its worst
price of the last bar at once. On 2026-12-13 00:00 UTC the logged `DAY_ROLLED` equity was
below the logged equity at the same moment by $37.62 (1.51%) on main, $16.61 (0.67%) on
degen and $11.57 (0.46%) on spot-perps; top10's 16 day rolls (Nov 26 to Dec 12) were off
by $3.99 on average, at most 0.68%.

Effects: the daily loss limit (15% main/degen, 5% spot-perps) tripped that much later than
set, and the free model's "day P&L" in per-trade reviews (from `DAY_ROLLED`) looked better
than it was.

## Decision

Roll the day with the bar's close for every market (`closes`), falling back to `marks`
when a caller passes no closes. Stops and liquidations still use the adverse extreme.

## Consequences

- No risk value changes; the daily loss breaker now measures from the same equity the
  bots report. It can only trip earlier than before, never later.
- Replays that call `mark()` with closes get the same correction.
