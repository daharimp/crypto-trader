# 2026-12-17: Follow lane fake rug wins

Health checks at 08:25 and 16:25 UTC: the follow lane showed $180k, then $805k, from $10k.
Rug closes sold at prices 13,000-41,000x the entry (another market's price), and the capped
impact model paid 10% of that paper value.

- [x] Watch prices only SOL/USDC/USDT pairs; PRICE rows carry the pair
- [x] Constant-product fills; same-price take-profit steps as one swap; skip empty pools
- [x] Rug exit at no more than the pre-collapse price
- [ ] After deploy: check the replayed summary in the ops repo
- [ ] Moonbot uses the same capped impact model; check whether its sales need the same bound
