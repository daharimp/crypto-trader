# ADR-067: Dashboard redesign: sidebar, interactive charts, meme radar

- Status: accepted (display only; paper)
- Date: 2026-12-15
- Asked by: the owner ("a more interactive, fluid, modern, and UI design dashboard for the
  trader"; use the design tools available)

## Context

Trader Desk (ADR-026, ADR-037) showed every account well on a phone, but on the Mac it was a
phone layout stretched wide: one account at a time behind a row of buttons, a static value
line with one point per day, and no view of the new meme coin recorder (ADR-066).

## Decision

The page keeps every account it showed (Leverage, Degen, Spot-perps, Spot and All), every
section, and its read-only rules (GET only, nothing loads from another host, one `fetch`).
It changes how they are shown:

- **Sidebar** on wide screens (accounts with value, change and a small line each, kill
  switch, recorder status, appearance, command menu); on phones the same accounts become a
  sliding row of chips and the sections still swipe.
- **Interactive value chart** (bundled Lightweight Charts): bar by bar from the per-bar
  equity log (ADR-041), green above the starting amount and red below, a tooltip with the
  value and the gap to the start, and 1D / 3D / 1W / All ranges. The chart is rebuilt only
  when its data changes, so zoom and hover survive the one-minute refresh.
- **All accounts** compares the accounts as returns since each run started, one line each on
  one scale (no second axis), coloured with the dataviz reference categorical slots checked
  with its validator on both surfaces; text never wears the series colours.
- Headline tiles, money at work with a long/short split, the rules each bot follows (stop,
  take-profit ladder, AI mode), an activity feed, sortable and filterable positions with a
  table view and each position's current stop, trade filters with a running total, and AI
  grades by action.
- **Meme radar**: the recorder's health, counts, failing sources, warning signs, and the coins
  it follows with their latest snapshot and RugCheck read, searchable and sortable.
- A command menu (Ctrl/⌘ K or /), R to refresh, a refresh countdown, number count-up, toasts
  for newly closed trades, and loading placeholders.

Server additions are read-only and change no trading or risk logic:

- `equity_bars` on each paper perps account (newest 3,000 lines of its equity log).
- `stop_price` and `tps_hit` on each open position, from the account's own state file
  (`moved_stop` if set, else `initial_stop`). Spot-perps stores none because its stop is
  computed every candle (ADR-044); the page says "set each candle".
- `GET /api/meme-recorder` from `trader.ui.meme.MemeFeed`: reads `state/meme-recorder.json`
  and today's event log incrementally (yesterday's names and safety reads once at start;
  only the newest 8 MB of snapshots on the first read). Trade hashes never leave the server.

## Consequences

- Two new static files (`overview.js`, `meme.js`), served by exact name like the others;
  the ADR-030 safety test now checks them too.
- The dashboard container already mounts `data/` read-only, so no deploy change is needed.
- Nothing on the page can trade, change a setting or reach another host.

## Addendum (2026-12-15): spot leaves the page, Moonbot joins

The owner asked to "get rid of spot" (the purple account) and to see the meme trader. So:

- The spot account is no longer listed or added into "All". The spot session's files and
  `/api/status` are untouched; only the page stops showing it.
- `GET /api/moonbot` (`trader.ui.moonbot.moonbot_payload`) reads Moonbot's
  `state/moonbot-summary.json` and `logs/moonbot-events.jsonl` (ADR-069), read-only, and
  shapes them like the other accounts: value, the approved starting balance from
  `configs/meme/moonbot.yaml` (None while TBD), a value line with one point per closed
  trade of this run, open coins with stop, take-profits hit and an estimated gain at the
  meme recorder's latest price (`MemeFeed.lookup`), and closed trades. A rug is shown as
  "rug: written off". Before Moonbot's first run the route answers `{"running": false}`
  and the page says it has not started and why.
- Moonbot takes series slot 4, now gold (#f2a600 light, #d28e05 dark); slots 1 to 4 passed
  the dataviz palette validator in both modes (light contrast WARN: every series is also
  named in text).

Later the same day: a settings version change archives the running Moonbot run, including
its summary (ADR-070), and the new run writes a summary only after replaying the recorder's
history. In that gap `state/moonbot.json` exists without `moonbot-summary.json`, and
`/api/moonbot` answers `{"running": true, "starting": true, "started_at": ...}`. The page
then shows "starting…" instead of "not running".
