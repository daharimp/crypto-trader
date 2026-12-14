# ADR-065: Journal liquidation prices with significant digits, not cents

- Status: accepted (paper only)
- Date: 2026-12-14
- Found by: the daily scheduled review of 2026-12-13

## Context

The `OPENED` event wrote `liquidation_price` rounded to whole cents. That is fine for BTC
or ETH but wrong for the sub-dollar coins the bots now trade (TRX about $0.27, DOGE about
$0.048, XRP about $0.78). The value flows into the per-trade facts pack
(`trade_log.py`), the dashboard and the session's console line.

Recomputing the liquidation price from every `OPENED` event in the ops-repo logs (47
events, Nov 15 to Dec 13; close fee 7 bps, maintenance 20 bps, as in the configs) found
11 events on DOGE, TRX and XRP whose logged distance to liquidation was off by 0.5 to 10
percentage points. Example: degen TRX short of 2026-12-13 00:03 UTC, entry 0.272784,
real liquidation 0.284795 (4.40% away, inside the 3.5% rule), logged as 0.28 (2.65%).
The free per-trade reviewer read 2.65%, graded the trade "poor" and said it broke
`min_liquidation_distance_pct`. It did not; the risk check (`risk.py`) always used the
unrounded value.

## Decision

`trader.perps.math.price_text()` formats a price with six significant digits in plain
notation (never finer than whole units, never scientific notation). `OPENED` uses it for
`liquidation_price`. Dollar amounts (P&L, fees, size, collateral) stay in cents.

## Consequences

- Reviews, the dashboard and the console show the true liquidation distance for every coin.
- Old events keep their cent-rounded values; readers already parse either form.
- No risk value, order, stop or sizing changes. Paper only.
