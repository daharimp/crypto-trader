# ADR-108: An AI bank may also move the stop

- Status: accepted (paper only)
- Date: 2026-12-29
- Source: market intel report of 2026-12-29 08:35 UTC.

## Context

At 08:02 UTC the AI on main answered one call on its SOL short: bank half, and "move the stop from
64.01 to breakeven at 60.97". The half was banked. The stop stayed at 64.01, because code read
`stop_price` only for `tighten_stop`. Nothing in the journal said the stop was dropped, and the
phone alert said "stop moved up", a phrase meant for ladder steps.

In all perps journals so far, 3 of 17 applied AI banks on the running accounts named a stop:
degen BTC (Dec 22), spot-perps-500 XRP (Dec 28) and main SOL (Dec 29). On degen the
AI tightened the stop further an hour later, so nothing was lost there.

## Decision

1. An applied `take_profit` that leaves part of the trade open also moves the stop to its
   `stop_price`, under the same checks as `tighten_stop`: only tighter, and not at or past the price.
2. If the stop may not move, the bank still stands. `AI_DECISION` carries `stop_moved` and
   `stop_refused`, and the alert, the trade chart and the reviewer's notes use them.
3. The alert for an AI bank no longer claims that the stop moved.

## Consequences

- No stop can be widened or removed. No size, leverage, ladder or stop setting changes, and the AI
  prompt is unchanged.
- Trades already open keep their stops until the AI answers again.
