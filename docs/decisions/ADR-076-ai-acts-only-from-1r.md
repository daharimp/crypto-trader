# ADR-076: The AI manages a position only once it is 1R in profit

- Status: accepted (paper only)
- Date: 2026-12-16
- Found by: the daily scheduled reviews of 2026-12-14 and 2026-12-15

## Context

The AI step (ADR-059) asks the model about the account once a position is `ask_from_r` (1R)
in profit **or an entry is due**. When it asks, every open position comes along "so the model
sees the whole account", and the model could act on all of them. On degen (1h) an entry
question came almost every hour (HYPE long, skipped 14 times on Dec 15), so positions near
break-even were put in front of the model every hour even though none had reached 1R.

On Dec 15 that cost degen most of its day: at 06:03 UTC, ahead of US PPI, it tightened SOL
(0.21R) and ZEC (0.05R) stops into the range, at 11:03 it tightened ETH (0.01R) and closed SOL
(-0.22R). ZEC and ETH were stopped by the tightened stops (-$85, -$195), SOL closed at -$85.
Main and the twins held the same coins with their rule stops, which all survived; held to
00:02 Dec 16 the three would have been about +$320. Dec 14 showed the same pattern at smaller
size (five shorts closed at -0.1R, a LINK stop tightened inside the range).

## Replay (EXP-2026-030)

Every applied `take_profit`, `tighten_stop` or `close` on a position below 1R in the ops logs
(Dec 12 runs and Dec 15 runs, 30 calls) was compared with holding that slice under its
previous stop for 24 hours, on the prices the bots journaled:

| run | calls | AI minus rules |
|---|---|---|
| degen, Dec 12 run (Dec 14-15) | 19 | -$91.65 |
| main, Dec 12 run | 4 | -$12.44 (about +$7 after the HYPE wick the samples miss) |
| spot-perps, Dec 12 run | 1 | -$0.06 |
| degen, Dec 15 run | 6 | -$686.86 |
| all | 30 | about -$771 |

Small sample, one regime (a steady downtrend with sharp bounces), hourly prices that miss
wicks. It supports the direction, not a size.

## Decision

`ai_trade_decisions.act_from_r` (assistant setting, default off): a position below that many
R is still shown to the model (with `may_act: false`) but the only call code accepts for it is
`hold`; its stop and TP ladder manage it. Shipped at 1, the same as `ask_from_r`, so the model
manages exactly the positions it is asked about. Entries, skips and re-entries are unchanged.

This changes no stop, take-profit, size or leverage value; it narrows what the AI may do.
Undo by deleting `act_from_r` from `configs/assistant.yaml`.

## Consequences

- Fewer AI calls apply on degen; the rules alone run positions between their stop and 1R.
- The AI can no longer cut a loser early. On these two days that helped once (main HYPE,
  about +$8) and hurt in most other cases.
- Refused calls journal `refused` with the reason and are never graded (ADR-060).
