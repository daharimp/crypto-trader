# ADR-073: Market intel (volume, liquidity, funding, news, regime, events) for the AI panel

- Status: accepted (paper only, advisory only)
- Date: 2026-12-15

## Context

The owner, 2026-12-15: have Claude "gather current information and run analysis on the
market in conjunction with a hyperfocus on tracking volume, liquidity, and news and feeding
it to you ... how can we automate this task". Card: Claude writes the report **every 2
hours**. The owner also approved a market regime label (trending, choppy or squeezing, with a
bounce-risk flag for a mostly-short book) and an event calendar (CPI, Fed, unlocks, big
listings, 24h ahead), both advisory.

The cloud sandbox cannot reach exchange APIs (proxy 403); the server can. The macro analyst
(ADR-061) only saw GDELT headlines and the Fear & Greed index.

## Decision

Two layers, both free:

1. **Server numbers** (`trader.intel.market`): on each macro refresh (hourly), the server
   reads Hyperliquid's public info API (keyless, read-only POST; no wallet, no orders) for
   every coin the bots trade: mark, 24h change, 24h notional volume and its ratio to the
   previous 7 full days' average, funding (hourly and annualised), open interest (USD) and
   its 24h change, USD depth within +-2% of mid, book imbalance, spread, and a `crowding`
   label (`crowded_short` when shorts pay >=10%/yr while OI grows, `crowded_long` at
   >=30%/yr). Saved to `data/state/market-intel.json` (pushed hourly to the ops repo) and
   logged to `data/logs/market-intel.jsonl` (8 days). A figure that fails is `None` with the
   reason; nothing is guessed. Liquidation totals have no free keyless source: unknown.
   It lives outside `trader/perps/` because that package allows only body-less GETs (ADR-024
   safety test), and Hyperliquid's info API is POST-only.
2. **Claude analyst report**: a scheduled Claude task (every 2 hours) reads those numbers
   from the ops repo, searches the web for news, sentiment and the event calendar, and
   commits `intel/latest.json` (format below) plus `intel/<stamp>.md` to the ops repo.
   `push_status.sh` copies it to `data/intel/claude-latest.json`. The bots use it while it
   is under 8 hours old, reduced to known fields and cut to size.

The macro analyst gets the numbers and the report with the headlines. The decider,
challenger and orchestrator get a compact `intel` block with every decision, with the note
that it never justifies a bigger position, a wider stop or removing a stop.

Advisory only: nothing here places, sizes or changes a trade. Every model call still passes
`ai_decisions.apply`, which applies only calls that lower or keep risk. No risk value
changes. A broken or missing intel file never blocks a decision.

### `intel/latest.json` format

```json
{
  "as_of_utc": "2026-12-15T04:00:00Z",
  "regime": "trending_down | trending_up | choppy | squeezing",
  "bounce_risk": {"level": "low | med | high", "reason": "..."},
  "coins": {"BTC": {"bias": "bullish | bearish | neutral", "confidence": "low | med | high",
                    "reason": "..."}},
  "calendar": [{"when_utc": "2026-12-16T13:30:00Z", "event": "US CPI", "coins": "all",
                "impact": "high"}],
  "events": ["last 24h news that matters, with source"],
  "takeaways": ["five bullets"],
  "memes": [{"symbol": "...", "note": "...", "red_flags": "..."}],
  "sources": ["url (timestamp)"]
}
```

## Consequences

- One more Hyperliquid call set per hour (about 13 requests), no new keys or services.
- The ops watchdog (ADR-072) should watch `state/market-intel.json` (data, 3h) and
  `intel/latest.json` (ops repo, 3h).
- Judge the effect forward from `AI_DECISION_GRADED` before and after this deploy; LLM
  calls cannot be replayed honestly.
- Moonbot has no model step; its meme section is for the owner and the meme thread until
  Moonbot gains one.

## Amendment (2026-12-17): refresh hourly from the main loop, not from an AI request

The snapshot was only taken inside the macro analyst's refresh, which runs only when a bot asks
the AI something. On Dec 17 every bot was flat with no signal after 16:07 UTC, so nothing was
asked and `state/market-intel.json` stayed at 16:07 for hours (the watchdog flagged it). Earlier
multi-hour gaps (12:07 to 16:05) had the same cause.

Now every perps service's main loop calls `trader.intel.refresh.refresh_if_stale` once a minute
after its cycle, in a background thread (one at a time) so a slow venue never delays a
cycle. The first service in a new UTC hour takes the snapshot (with headlines); a
non-blocking lock (`state/market-intel.lock`) makes the others skip, and a failure is printed
once and never stops the session. The macro analyst still refreshes its own view as before. The
snapshot is taken at about :00-:01 each hour, before the status push at :20 and the Claude
report at :30. Snapshot writes use per-writer temp files, since the macro analyst's refresh
can write at the same moment. Still advisory and paper only: nothing here can touch a trade.
