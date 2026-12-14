# ADR-066: Meme coin data recorder on Solana (records, never trades)

- Status: accepted (read-only data collection)
- Date: 2026-12-14
- Asked by: the owner (thread "Build a degen meme coin trader"; chose Solana on a decision card)

## Context

The owner wants a degen meme coin trader: volatility and liquidity filters, tracking wallets
tied to scam coins, following whale and smart wallets, and finding coins early. Research
(project doc "Degen meme coin trader: platform research and paper-bot plan", 2026-12-14)
found that sniping launches loses after fees and delay in every published test, that 74% of
ordinary Solana meme coin buyers lose, and that copying screened smart wallets earns a few
percent per coin at best once bundle and sniper wallets are filtered out. Wallet scores and
a scam-wallet graph need history before they mean anything, and a paper bot needs recorded
prices to replay against.

Solana was chosen for paper trading because it has by far the most launches and the best
free data (on 2026-12-14 GeckoTerminal listed 20 new Solana pools in 45 seconds and 14 new Sui
pools in 2.5 days). Live trading is out of scope: Jupiter's terms bar US wallets, and any
live route needs its own decision.

## Decision

A new read-only package, `trader.meme`, and a service, `meme-recorder` (`trader meme record`),
collect from three free, keyless sources:

- GeckoTerminal: newest Solana pools (every cycle) and a pool's last 300 trades with the
  buyer's wallet (at 10, 30, 120 and 360 minutes of age).
- DexScreener: price, liquidity, volume, buy/sell counts per coin, every minute for the first
  two hours, then every five minutes, for 24 hours.
- RugCheck: mint and freeze authority, holder concentration with pool accounts left out, LP
  lock, insiders, creator and top holder wallets (at 1 and 30 minutes).

Only pools with at least $10k liquidity when first seen are tracked, at most 300 at once.
Events go to `data/meme/recorder/<day>.jsonl` (finished days gzipped); working state to
`data/state/meme-recorder.json`. Settings live in `configs/meme/recorder.yaml`; a missing or
invalid value stops the service with exit 3. They are collection settings, not risk values.

The package holds no wallet, imports no chain or exchange library, reads no environment
variable and sends nothing but GET requests; a safety test checks that. The watchdog expects
the container to run and alerts when the recorder has had no good fetch for 20 minutes. A
failing feed is logged in plain words (not as an error line) and retried next cycle.

## Consequences

- About 1-2 weeks of data before wallet scoring, the scam graph and a paper bot are built on
  it (each its own pull request; any risk value waits for the owner).
- Disk: roughly tens of MB a day before gzip. Nothing deletes old days yet.
- Sui and Base can be added as further chains later; the parsers are per source.
