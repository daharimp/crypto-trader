# ADR-103: Freeze wallet-follow, trim Moonbot, retire Moonbot-500

- Status: accepted (paper only)
- Date: 2026-12-29
- Source: UD-50, owner's card, 2026-12-29 01:38 UTC, "Approve, freeze and trim": "Wallet-follow
  rules freeze until end of February, Moonbot buys only pools over $300k, Moonbot-500 stops. Runs
  are archived first."

## Context

On 2026-12-29 01:20 UTC Moonbot's $10,000 run stood at $2,148 and the $500 twin at $62. Moonbot's
journal has 58 closed trades: the 37 opened in pools of $300,000 or more lost $59 together, and the
21 in smaller pools lost $7,394. (The journal's sum, $7,453, is $676 less than the net loss in the
account summary; the cause was not looked into.) The larger pools still had three total losses to
rugs, so the new minimum cuts the losses seen so far; it is not evidence of a profit.

## Decision

1. **Moonbot v5:** `min_liquidity_usd` 50,000 -> 300,000. No risk value changes. The version change
   archives the v4 run (state, summary, journal, AI answers) and starts a new one at $10,000.
2. **Moonbot-500 is retired.** `scripts/ops/retire.sh`, run by the watchdog, archives the run and
   checks the copy, stops the container, archives again to include its last seconds, then removes
   the container. If the first archive fails, the bot is not stopped. `meme moonbot archive` copies
   the files and writes `archive.json` (sizes, SHA-256, final totals); the originals stay, so the
   dashboard keeps the final account. `meme moonbot run --account 500` refuses to start.
3. **Wallet-follow is frozen** until the pass-or-stop review on 2027-02-28: only bug and safety
   fixes. It passes only if the mean return per trade since 2026-12-29 is above zero with a 95%
   range that excludes zero. Otherwise the lane is archived and stopped, with the owner's OK. Its
   version stays 1, because a change would reset the run under review.
4. The meme lanes are research, not a path to live trading.

## Consequences

- Positions open at the change are not sold or booked: they stay in the archived summary at their
  last price.
- Moonbot's wallet and scam books are rebuilt from every recorded day at each start, whatever the
  run's start, so the wallet-follow list survives. The old list file stays until the rebuild ends.
- The retirement is a watchdog step, not part of `autodeploy.sh`, because the deploy that brings
  this change still runs the old copy of that script. It happens within about 15 minutes.
- Moonbot has fewer coins to choose from, so it may be quiet for longer.
- Undo: put the service back in `docker-compose.yml`, `common.sh` and `health.py`, and take it out
  of `retire.sh` and `MOONBOT_RETIRED`.
