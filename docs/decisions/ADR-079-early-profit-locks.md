# ADR-079: Take-profit 1 at a chart level, and an early breakeven stop

- Status: accepted (paper only); on for main (chart TP1) and degen (breakeven at 1.5R)
- Date: 2026-12-17
- Asked by: the owner, 2026-12-17 ("the 3Rs should be based on technical analysis to lock in
  profits. We need to secure gains before we let it all be lost")
- Owner decision: UD-45 (card, 2026-12-17 03:22 UTC: "Chart TP1 on main, 1.5R lock on degen")

## Context

On 2026-12-16 the all-short book reached about 1 to 1.5R on several coins and the evening
bounce took it all back: the ladder (ADR-045, UD-36) sits at 2R/4R/6R and the stop does not
move before TP1. Earlier replays (EXP-2026-022, -029) found that every early lock cuts return,
because the top tenth of trades makes more than all the profit.

## Replay (EXP-2026-033, `research/run_exp033.py`, `research/EXP-2026-033-results.txt`)

Six live coins, live settings, 12% of equity a trade, trend signal only (no AI step, no
reversal flip), dev 2020-10..2024 and hold 2024..2026-11. Chart levels are confirmed 4h swing
highs/lows (3 candles either side) from the last 180 days; a target sits 0.1R in front of its
level. "Gave back" = trades that were at least 1R up and still closed at a net loss.

| account | window | current | chart TP1 (1-2.1R) | all 3 TPs at chart levels | breakeven 1R | breakeven 1.5R |
|---|---|---|---|---|---|---|
| main | dev | 84.8 | 99.3 | 101.7 | 50.8 | 71.1 |
| main | hold | 134.8 | 66.9 | 14.7 | 117.1 | 102.5 |
| degen | dev | 8.2 | -9.6 | -0.7 | -12.3 | 15.4 |
| degen | hold | -47.8 | -59.7 | -83.3 | -64.7 | -47.2 |
| spot-perps | dev | 70.9 | 20.8 | 20.3 | 62.8 | 65.1 |
| spot-perps | hold | 70.2 | 19.6 | 11.7 | 57.6 | 63.3 |

Gave back: about 8% of trades today; 2% with chart TP1; 0.2% with breakeven at 1R; 5.5% with
breakeven at 1.5R. Swing-structure and 3xATR chandelier trails were worst on every account.
Spot-perps has no ladder and any ladder cuts it to about 20%/yr, so it stays as it is.

## Decision

Two optional per-account risk settings, absent = off:

- `risk.take_profit_1_chart_max_r` (needs the ladder; 1 <= value < TP2): TP1 is fixed when the
  trade opens, just in front of the nearest confirmed 4h swing level (support for a short,
  resistance for a long) between 1R and this value (`trader/perps/chart_levels.py`); with no
  level in range it stays at `take_profit_1_r`. It still closes its share and moves the stop
  to breakeven. Stored on the position (`chart_tp1`) so a restart keeps it. The session reads
  4h candles for it (Kraken serves about 120 days).
- `risk.breakeven_at_r` (needs a stop; below TP1): once a bar's favorable extreme reaches this
  many R, the stop moves to the entry price with fees covered (`STOP_TO_BREAKEVEN` event). If
  that bar then closes past the new stop the trade exits at the close, as after a take-profit.

Both only move a stop toward profit; neither removes or widens one. The owner set main to
2.1 (chart TP1) and degen to 1.5 (breakeven). The $500 twins and spot-perps keep neither.
Runs continue; the change is journaled as `SETTINGS_CHANGED`.

## Consequences

- Fewer trades turn a 1R gain into a loss; total replay return is lower on main in 2024-26.
- Judge it forward from closed trades before and after each bot's `SETTINGS_CHANGED`.
