# ADR-070: Moonbot buys on a market-first entry score; wallets and social add weight

- Status: accepted
- Date: 2026-12-15
- Related: ADR-066 (recorder), ADR-069 (Moonbot)

## Context

ADR-069 bought a coin only when two proven ("smart") wallets bought it. The owner rejected that
on 2026-12-15: trades should rest mostly on volume, liquidity, buy pressure, VWAP and ordinary
momentum, with X/Twitter and TikTok attention on top; proven wallets are advisory, adding weight
when one buys early or buys big. Tracking wallets tied to rugged coins stays.

Data limits checked the same day:
- Solana meme coins trade in AMM pools, so there is no order book or liquidity heat map. Pool
  depth and the buy/sell flow stand in for them.
- X's API is pay per use (about $0.005 per post read; Basic and Pro retired in 2026).
  LunarCrush starts around $90 a month and may not cover coins in their first hours. TikTok's
  Research API is closed to commercial use. Paid social data waits for the owner's choice.
- DexScreener's free pair data says whether a coin lists an X account and website, and whether
  it bought boosts. The recorder now saves these.

## Decision

- `trader.meme.signals` scores each snapshot. Market checks: 5-minute volume vs liquidity,
  volume rising vs the hour's pace, buy share and buy count, liquidity not shrinking over 15
  minutes, price above its VWAP since launch but not stretched far above it, price up over 5
  minutes and the hour. Extra checks: a proven wallet bought within 30 minutes of launch, a
  proven wallet bought at least $2,000 at once, an X account, a website, a paid boost.
- Each check carries points in `configs/meme/moonbot.yaml` (`signals`). A coin buys when its
  total reaches `min_score` and its market points alone reach `min_market_score`, so wallets
  and social links can never trigger a buy by themselves. Safety and scam gates are unchanged.
- The OPENED journal line keeps the score and the checks that passed, so reviews can measure
  which checks earn money.
- A settings version change archives the running Moonbot run (state, summary, journal) under
  `data/archive/moonbot/<start>-v<old>/` and starts a new run, because a replayed run would
  otherwise rewrite its past trades under new rules.

## Consequences

- No risk value changes. The thresholds are first guesses meant for paper data; the daily
  review should compare each check's hit rate before tuning.
- Real X mention counts need a paid source and an owner decision.
