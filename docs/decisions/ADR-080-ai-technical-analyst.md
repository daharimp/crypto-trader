# ADR-080: AI technical analyst on the panel (shadow first)

- Status: accepted
- Date: 2026-12-17
- Related: ADR-059/060 (AI step and grading), ADR-061 (panel), ADR-070 (follow window),
  ADR-073 (market intel), ADR-076 (AI acts only from 1R)

## Context

The owner (2026-12-17): "i want AI to do TA as well, because the AI should be judging the code
and deciding the best indicators to use like VWAP, liquidity heatmap. It is an AI crypto
trader", and "TA needs to adapt so the code can give facts and the AI interpret and improve the
facts its given." Until now TA was fixed Python (50/200 or 10/30 averages, 4h swing pivots for
TP1, 30-day breakouts) and no model saw indicators beyond 24 raw OHLC bars and two averages.

## Decision

- Code computes a menu of indicators per coin (`trader.perps.ta_menu`) from completed bars of
  the account's timeframe: RSI, Wilder ATR and its percentile, ADX/+DI/-DI, MACD histogram,
  EMA20/50 distance, Bollinger %B and width, rolling and daily VWAP, volume vs average, OBV
  direction, a volume profile (POC, value area), nearest swing high/low, range high/low. Levels
  are given in ATRs from the price. From the hourly intel snapshot (ADR-073) it adds funding,
  open-interest change, crowding, 2% depth, book imbalance and, new here, `liquidity_walls`: the
  three biggest resting bid and ask clusters within 8% from a coarser Hyperliquid `l2Book`
  (3 significant figures). Snapshots are kept 8 days in `logs/market-intel.jsonl`, so the walls
  form an hourly liquidity heatmap over time. `Bar` gained an optional `volume` (Kraken OHLC
  already returned it); figures that need volume are null without it.
- A fifth model, the TA analyst (`trader.perps.ai_ta`), picks the 2-5 indicators that matter
  in the current market for each coin, says why, and gives regime, bias, conviction 0-3,
  support/resistance and a short read. It may ask for other look-backs (RSI, ATR, VWAP,
  profile, range) from fixed choices (`ta_menu.CHOICES`); the next menu uses them. The model
  shapes which facts it gets; code still computes every number.
- One request per new bar per timeframe, cached in `state/ai-ta-<tf>.json` and shared by
  every account (a partial hit asks only for the missing coins; the save re-reads and merges,
  with a per-process temp file, because accounts run in separate containers on one volume).
  Requests count in each account's `daily_call_budget`, and the analyst only runs while an
  account has used under 80% of it, so the decider keeps the last fifth.
- Modes (`ai_trade_decisions.panel.ta_analyst.mode`): `off`; `shadow` (shipped): reads are
  journaled as `TA_READ` and graded as `TA_READ_GRADED`, and no other model sees them;
  `advise`: the decider, challenger and orchestrator also get the read as advisory `ta_read`.
  `every_bar: true` reads every new bar, not only when the decider is asked, so grades build up
  faster.
- Grading follows ADR-060/070: after the same follow window (24 hours), the move is measured in
  ATR x sqrt(bars). Long/short is right past +0.25 its way and wrong past 0.25 against; neutral
  is right inside 0.5 and wrong past 1. Each chosen indicator (menu keys only) shares the
  verdict, and the analyst sees a tally by bias and by indicator, so it can learn which
  indicators have worked lately.
- Guardrails are unchanged: the analyst cannot open, size, or widen anything. In `advise` mode
  its read is one more fact for the panel, whose calls still pass `ai_decisions.apply` (only
  calls that lower or keep risk). Every analyst failure, bad answer, corrupt cache or bad saved
  row journals `TA_READ_SKIPPED` or is dropped; the cycle and the rules carry on.

## Consequences

- Up to 24 extra requests a day on 1h and 6 on 4h per distinct coin set, inside the existing
  budgets. The account that misses the cache first pays; others reuse its read.
- Tuning and the track record sent with a request are per timeframe and come from whichever
  account asked; each account grades its own copy. Fine for shadow; revisit before `advise`.
- Switching to `advise` changes no risk value and may auto-merge as paper tuning once the
  shadow grades are good. Letting the analyst trigger entries, or move stops or take-profits
  beyond today's limits, is a risk change and waits for the owner.
