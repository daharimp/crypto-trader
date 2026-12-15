# ADR-069: Moonbot, a paper meme coin bot on the recorder's data

- Status: accepted (code); risk values pending owner approval
- Date: 2026-12-15
- Related: ADR-066 (meme coin data recorder), UD-39 (owner: $10,000 paper balance, 10% per trade)

## Context

The owner asked for a degen meme coin trader that follows whale and smart wallets, avoids
wallets tied to scam coins, and finds early coins. ADR-066 records Solana meme pools, price
and liquidity snapshots, RugCheck safety reads and buyer wallets. The owner named the paper
bot "Moonbot" and asked for "maximum damage on paper" to build data: $10,000 paper balance
and 10% of equity per trade.

Research (Dec 14) found sniping new launches loses after costs, while copying screened
smart wallets kept a small edge. So Moonbot buys only when wallets with a proven record buy.

## Decision

- New paper-only code in `trader.meme`: `params.py` (settings, fail closed on `TBD`),
  `wallets.py` (WalletBook smart-wallet scores, ScamBook creator and insider taint),
  `moonbot.py` (deterministic event engine), `feed.py` (reads and tails recorder files).
- Moonbot replays the recorder's events in order. There are no saved positions: a restart
  replays from the run start, so the same files always give the same trades.
- Entry gates, in order: safety report present, no tie to a rugged coin's creator or
  insiders, mint and freeze authority revoked, top-10 holder share cap, LP lock floor, no
  insider networks, minimum age, minimum liquidity, maximum run-up from first price. Then the
  trigger: at least N smart wallets bought within the window.
- Fills are pessimistic: the next snapshot price after the signal, plus price impact of
  2 x order / liquidity, plus the swap fee and a network fee. A gap through the stop fills
  at the snapshot price, not the stop.
- Exits: stop-loss on every position, TP1 (stop to entry), TP2 (stop to the TP1 level, then a
  trail from the peak), a time stop, half the trigger wallets selling, and a rug (liquidity
  collapse or the pool vanishing) written off at zero. A rug taints the creator and insiders.
- Daily loss limit halts new buys for the rest of the UTC day; 0 turns it off. The owner chose
  no daily stop (2026-12-15), so the shipped value is 0 and every trade keeps its own stop.
- Risk and cost values live in `configs/meme/moonbot.yaml` as `PerpValue` entries. Only the
  balance, size and daily stop (off) are approved (UD-39). Everything else is `TBD`, so `trader meme moonbot
  run` exits 3 until the owner approves the values. `replay` takes any resolved config file
  for research.
- No compose service yet: it would restart in a loop on exit 3. It is added in the PR that
  sets the approved values.

## Consequences

- No wallet, no keys, no signing, no transactions. The safety test covers the meme package.
- Moonbot does not touch the perps or spot accounts or their balances.
- Results depend on recorder coverage: trades are read at 10/30/120/360 minutes, so the
  wallet trigger can lag by minutes. That lag is part of the simulation, not hidden.
