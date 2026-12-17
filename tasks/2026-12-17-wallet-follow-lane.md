# 2026-12-17: Wallet watch and wallet-follow lane (ADR-085)

Owner: follow the winning wallets in early, sell before they sell; any launchpad; watch for
retired, washed and linked wallets and bundlers. Paper only. Values from the owner's card.

- [x] Follow list exported by Moonbot (smart wallets + early dumpers, minus creators/insiders)
- [x] Wallet watch service on the public Solana RPC + DexScreener prices
- [x] Follow lane: 5%, 5 open, 30% stop, 2x/3x/5x thirds, 30 min, exit when the wallet sells
- [x] Drop wallets that lose 3 follows in a row
- [ ] Group linked wallets (funding transfers, same-block buys) into one player
- [ ] Owner's KOL wallets in `extra_wallets`
