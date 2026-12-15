# ADR-075: $500 small-account paper twins

- Status: accepted (owner decision UD-43, card 2026-12-15 03:36 UTC)
- Date: 2026-12-15

## Context

The owner plans to go live with about $500 and grow it, and wants the same number of trades
but better setups and bigger % gains. The paper bots run $10,000 accounts on a model of no
venue (`generic_perps`), with fractional sizes and a 25x ceiling. A $500 account on the US
venue the owner would use (Kraken US perps; Coinbase US as backup, see the venue research
of 2026-12-12) meets limits a $10,000 paper account never shows:

- Whole contracts (Bitnomial rulebook for Kraken US perps, read 2026-12-15): BTC 0.01, ETH
  0.5, SOL 5, XRP 500, DOGE 5,000, LINK 50. At Dec 15 prices one contract is $280-$700.
- Leverage: Coinbase US caps at 10x; Kraken US publishes no higher cap.
- Coins: Kraken US lists neither ZEC nor HYPE.
- Fees: Kraken US about $0.0113 a contract a side (well under 0.01%), Coinbase US 0.02%
  taker. The bots' 0.07% a side stays as a cautious estimate that also covers slippage.

The owner picked "Same, plus bigger bets on best setups" over exact copies and over the
same sizes.

## Decision

Four new paper accounts run next to the $10,000 runs, which they never touch:

| Twin | Copies | Service | Settings |
|---|---|---|---|
| `main-500` | `jupiter.yaml` v14 | `perps-main-500` | `configs/perps/main-500.yaml` |
| `degen-500` | `jupiter-degen.yaml` v5 | `perps-degen-500` | `configs/perps/degen-500.yaml` |
| `spot-perps-500` | `jupiter-spot-perps.yaml` v4 | `perps-spot-perps-500` | `configs/perps/spot-perps-500.yaml` |
| Moonbot `500` | `moonbot.yaml` v4 | `moonbot-500` | `configs/meme/moonbot-500.yaml` |

Each starts at $500 and keeps its bot's stop, ladder, daily limit, costs and AI step. The
differences, all owner-approved by the card:

- Coins BTC ETH SOL XRP DOGE LINK (DOGE and LINK replace ZEC and HYPE), so six coins and
  the trade count hold.
- Setup-score sizing (ADR-054) from 6% to 24% of equity instead of 8-16%. Moonbot gets the
  same idea: `min_position_pct_of_equity` 6, `position_pct_of_equity` 24, straight-line by
  entry score from `min_score` to a perfect score (`Moonbot.size_pct`).
- Leveraged twins: `max_leverage` and `target_leverage` 10 (was 25); total size cap
  6 x 24% x 10 = 1440% of equity (Claude's number, approved by merging).
- Whole contracts (new optional `contract_size` per market, `risk.whole_contracts`): the
  size goes to the nearest whole number of contracts, at least one. If that needs more than
  `max_leverage`, the collateral rises to the least that carries it, never past the 24% cap
  or free cash; otherwise the open is refused with `PERP_BELOW_ONE_CONTRACT`. Raising the
  leverage to fit a contract brings the price stop closer (the stop is still 30% of the
  collateral posted), and the liquidation-distance check still applies.
- `spot-perps-500` stays 1x and sizes in fractions: at 1x no Kraken US contract fits a $500
  account, so it models a spot-like venue. Its shorts are therefore not something a US
  account could place at this size.

Plumbing: `ACCOUNTS`, `PACING` (180/210/240 s after a bar), review facts, the assistant's
account lists and AI budgets (60/120/60 calls a day), `PAPER_SERVICES`,
`EXPECTED_SERVICES`, compose, `watchers.yaml` quiet hours, the watcher for Moonbot (now per
account), and the dashboard (`/api/twin/<name>`, four account buttons; the twins stay out of
"All accounts" so that total still reads as the $10k runs). The status push already copies
every state and log file.

## Consequences

- Paper only; nothing live and no real money. Going live stays a separate owner decision.
- 24% positions concentrate risk: a stopped 24% trade on main-500 loses about 7% of the
  account, and Moonbot's 35% stop on a 24% buy about 8.4% (a rug that gaps through the stop
  can lose the whole 24%).
- Free OpenRouter calls rise to about 800 of the 1,000 a day the credit allows.
- Contract sizes are venue facts read from the rulebook; recheck them before any live step.
