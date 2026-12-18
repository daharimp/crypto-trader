# ADR-085: Wallet watch and wallet-follow lane (meme coins)

Status: accepted (2026-12-17). Paper only.

## Context

The owner (2026-12-17): degen meme trading means getting into the right coin early behind the
wallets that win, taking 2x, 3x and sometimes 5x, and "selling before those wallets sell out".
That includes the rug game: get in, take the quick gain, get out before the dump, whether the
rug comes after 10 minutes or 2 hours. Watch other launchpads too, not only pump.fun. Smart
wallets retire, wash, link up, and bundler apps buy from many wallets at once.

ADR-081's shadow study showed that buying safety-skipped coins blind loses money: half of all
rugs die 11 minutes after launch and only 32% ever touch 2x. The edge, if any, is in *who*
buys, not in the coin alone.

Feeds checked on 2026-12-17: PumpPortal's trade streams now need an API key and a funded
wallet and cost 0.01 SOL per 10,000 trades (real money: not used). Helius's free plan (1M
credits, about 50 GB a month of websocket data) is far too small for every pump.fun log. The
public Solana RPC websocket is free and keyless, and one ``logsSubscribe`` per wallet is light.

## Decision

1. **Follow list.** The main Moonbot already learns wallet records (ADR-069 ``WalletBook``) and
   rug ties (ADR-071 ``ScamBook``). Every 5 minutes it writes
   ``data/state/meme-follow-wallets.json``: wallets with at least 3 coins in and out, half of
   them wins, profit overall, not a bot, active in the last 3 days, never a creator or insider
   of a rugged coin; top 100 by profit. Early dumpers stay in: they sold before the rug. Owner
   wallets (KOLs) can be added in ``configs/meme/watch.yaml`` ``extra_wallets``.
2. **Wallet watch** (service ``meme-watch``, ``walletwatch.py`` + ``watch_loop.py``). One
   ``logsSubscribe`` (``mentions``) per followed wallet on the public RPC; each new signature
   is read once with ``getTransaction`` and the wallet's own SOL and token balance changes
   give the trade. This works the same on every launchpad and DEX. Coins a followed wallet
   bought in the last hour are priced from DexScreener every 20 seconds. Each trade keeps its
   slot, so same-block buys (bundlers) can be grouped later. Read-only, no keys.
3. **Follow lane** (service ``follow``, ``follow.py``). Event replay like Moonbot. A followed
   wallet's buy of at least 0.2 SOL in a coin whose pair is at most 2 hours old triggers a
   paper buy on the first price at least 2 seconds later. The owner's card values (UD-40):
   $10k, 5% a trade, 5 open, 30% stop, a third sold at each of 2x, 3x and 5x, a 30-minute time
   limit. Any followed wallet in the position selling closes it on the next price. A rug
   (liquidity under 10% of its peak) sells whatever is left. A wallet whose last 3 followed
   trades all lost is dropped for the run and left off the follow list.

## Consequences

- New services ``meme-watch`` and ``follow`` (paper list, watcher feed on the watch heartbeat).
- The lane trades only once wallets qualify and act; days with no followed buys are flat.
- Fills are approximate: DexScreener prices every 20 s, a price-impact model, not the real
  bonding curve. A copy trade can never beat the wallet it follows.
- The public RPC can throttle or drop; the watch reconnects with backoff and the heartbeat
  shows when it is quiet.
- pump.fun's terms exclude US users, so a live version of this lane needs a venue the owner
  can use; live trading is a separate, owner-approved change.
- Next: group linked wallets (SOL funding transfers, same-block buys) into one player.

## Amendment, 2026-12-17: pricing that a pool can actually pay

The first day booked fake wins of up to +$2.97M on ~$500 trades, all on "rug" closes: when a
coin's real pool emptied, the deepest pair DexScreener still listed was quoted in some other
token, whose own USD price was wrong (a 0.000039 coin showed 0.4937). The old impact model,
capped at 90%, then paid 10% of that paper value on the sale. The fake equity also inflated
every later position to $10k-$40k, which lost ~95% a trade in small pools.

- The watch prices coins only from pairs quoted in SOL, USDC or USDT, and each ``PRICE`` row
  names its pair. The recorder keeps its old choice (deepest pair, any quote).
- Fills use constant-product math: buying ``u`` costs ``price * (1 + 2u/L)``; selling tokens
  worth ``v`` returns ``v / (1 + 2v/L)``, never more than the pool's quote side (``L/2``).
  The 1% swap fee comes off each side. Take-profit steps hit on one price sell as one swap.
  A coin with no liquidity is skipped (``no_liquidity``).
- A rug exit sells at no more than the last price before the collapse: pulling liquidity never
  raises what tokens fetch.

No risk value changes (UD-40 is untouched) and the version stays 1, so the running paper run
is not reset: its next restart replays it from its start with the corrected pricing. Journal
rows already written stay as they were; the summary reflects the replay.

## Amendment (2026-12-18): hold one-quote price jumps

The daily review of Dec 17 found that a fake win was still booked after the pricing fix above.
At 19:30 UTC one quote priced coin `9fcbiLbT…` at $433.95. The lane had bought it at
$0.0000129, so that quote was 33.7 million times the entry. It filled all three take-profit
steps at once and booked +$52,883 on a $189 position, which is the whole of the run's profit.

- A price more than ``filters.max_tick_jump_x`` (default 20) times the coin's last price is
  held: it is journaled as ``PRICE_HELD`` and otherwise ignored. If the next price is within
  2x of the held one, it is accepted as a real move; if not, the held price is dropped.
  Prices come every 20 s, so a real jump costs one quote of delay.
- A held quote whose pool has collapsed below the rug threshold still closes the position as
  a rug, at the last accepted price.
- Only upward jumps are held. A falling price still triggers stops and rugs at once.
- While a quote is held, a wallet sale and the time limit still close the position, at the last
  accepted price.
- Limits: a bad pair that keeps quoting about the same wrong price confirms itself on its
  second quote, and a real pump that more than doubles on every quote is not acted on until
  it slows down. The first quote after a buy signal has nothing to compare against.

No risk value changes and the version stays 1, so the run is not reset. Its next restart
replays it with the guard, and the summary drops the fake win. Rows already in the journal
stay as they were.
