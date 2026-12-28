# ADR-099: Hold study for quiet coins in the follow lane (shadow only)

- Status: accepted (measurement only, paper)
- Date: 2026-12-28
- Source: owner, 2026-12-28 23:37 and 23:39 UTC: quiet price action may be top holders waiting out
  "jeets", and "as long as we differentiate a dead/pulled pull from no price action".

## Context

The follow lane sells after 30 minutes (UD-40) or when a followed wallet sells. The owner asked
whether it should hold a coin that is only quiet. The journal cannot answer that: it has no prices
after a sale. It does show where to look (Dec 17-28): of 27 time-limit sales with a matching buy,
one was within 20% of its entry price and the median was 2.3x, so the limit mostly ends winners.
Quiet coins mostly leave because the followed wallet sold.

## Decision

1. `src/trader/meme/follow_hold.py` holds each coin on in shadow after a `time_stop` or
   `wallet_sold` sale, for 15, 25, 60 and 120 minutes, and compares it with the sale the lane made.
   The lane's stop, take-profits, rug exit, fills and costs stay on. `guard` variants also sell when
   price or pool falls 20% below its level at the sale.
2. Quiet and dead are kept apart. Rugs, stops and unpriced coins never enter. A sale is
   `flat_steady` when, over the 10 minutes before it (at least 5, without a gap over 2), the price
   stayed within 20%, the pool within 20% of its high, and the pool still held half its peak since
   the buy; otherwise `flat_draining`, `moving` or `unclear`. A pool pulled
   during a hold counts as a `rug`; a coin whose price vanishes for 30 minutes counts as `dead`, at 0.
3. The watch keeps pricing those sold coins (`HOLD_WATCH`, at most 30 on top of its cap) and reads
   the top holders from RugCheck after the buy and after the sale (`HOLDERS`). Holders count as
   holding when the first top 10 keep at least 90%. An identical second report counts as unknown,
   because it may be cached.
4. A hold is scored only if prices were due to last to its end at the time of the sale. Past sales
   therefore score 15 and 25 minutes only, and have no holder data. Where due prices stopped anyway
   (`lost`), the summary also gives the average with those holds worth zero.
5. These numbers are a measuring stick, not settings. Each sale's price path is written to
   `data/logs/follow-hold-study.jsonl`, so other cut-offs can be tried without a new run.

## Consequences

- No stop, size, time limit or other lane rule changes, and no run is reset. A fault in the study
  switches the study off, not the lane.
- The extra prices also tell ADR-098's clock that the feed works, so a held coin that lost its price
  can reach its 30 minutes at times when no other coin would have been priced.
- The restart replays the run, so past sales since Dec 17 are scored at the first start.
- Any longer hold is a new rule with risk values: the owner picks it from the results.
- About one more DexScreener call every 20 seconds and two RugCheck reads per trade.
