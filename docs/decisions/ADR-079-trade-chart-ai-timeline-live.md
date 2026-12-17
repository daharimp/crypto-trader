# ADR-079: Trade chart, AI timeline and live updates on the dashboard

- Status: accepted
- Date: 2026-12-17
- Related: ADR-026/030 (read-only dashboard), ADR-059/060 (AI step and grades), ADR-067 (redesign)

## Context

The owner asked (2026-12-17) for a more interactive dashboard and picked, from a ranked list,
"trade chart + AI timeline + live updates" first. They also asked whether the bots really
consult the AI; the AI page listed calls, but not on the trade they belonged to.

## Decision

- `GET /api/trade?account=&market=&opened=` (`trader.ui.trade_view`): one trade from the
  account's event log, on public Kraken candles (1h, or 4h for trades older than 25 days,
  12 hours either side). It returns the entry, the opening stop, the take-profit levels (the
  account's ladder today, R = entry to opening stop, as `simulator.tp_price`), the liquidation
  price, the stop now (open positions, from the state file) and every moment as a marker:
  open, partial take-profits, stop moves (TP1 to about breakeven, TP2 to TP1, an applied AI
  `tighten_stop`), each AI call with its grade and reason, and the close. The account must be
  one of the six leverage accounts, the coin must match `^[A-Z0-9]{2,12}$` and have a known
  Kraken pair, and the time must look like a timestamp; nothing from the request reaches a
  path.
- `trade.js`: tapping a closed trade, an AI call, or opening a position shows the candles with
  those lines and markers, and a timeline; tap a marker or a row to jump between them. AI
  "hold" calls are small dots and folded away in the timeline (most calls are holds).
- `GET /api/stream` (`trader.ui.live`): Server-Sent Events. Each stream watches the live
  accounts' event logs from the moment it opens and sends new `OPENED`, `TAKE_PROFIT`,
  `CLOSED`, `LIQUIDATED`, `AI_DECISION` and `DAY_HALTED` lines (a fixed list of fields, no
  model text beyond the reason). At most 6 streams at once (each holds a server thread), each
  lasts 10 minutes and the browser reconnects; heartbeats every 15 s keep the Tailscale proxy
  open. `live.js` shows a pop-up (AI calls only when carried out) and refreshes the page; the
  minute refresh stays as the fallback.
- Still read-only: both routes are GET; the safety test now also checks that every
  `EventSource` points at `/api/`.

## Consequences

- The owner can see, per trade, what the AI said and whether the bot acted on it.
- Take-profit lines use today's ladder, so a trade opened before a ladder change shows the new
  levels; the timeline's fills are still the real ones from the log.
