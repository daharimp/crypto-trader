# ADR-079: Rug sprint shadow study and wallet watch (Moonbot)

Status: accepted (2026-12-17). Paper only, measurement and logging only.

## Context

On 2026-12-17 the owner asked for better wallet-activity monitoring, better rug filtering, and
a quick in-and-out strategy for coins that look like rugs: get in early, take 2x-3x, get out,
watched closely. Moonbot skips such coins today (they fail a safety gate). Two of its first
eight closed trades were rugs that cost $1,918 together, 35-108 minutes after the buy.

Two things were unknown: whether risky coins reach 2x-3x often enough, and fast enough,
before they die; and who sells a held coin between the recorder's sparse trade reads (at 10,
30, 120 and 360 minutes of age).

A quick lane needs new risk values (size, stop, take-profit, time limit). CLAUDE.md forbids
inventing them, so the owner picks them, and should pick from evidence.

## Decision

1. **Rug sprint study** (`src/trader/meme/sprint.py`). Every coin Moonbot skips for a
   safety reason while its market score qualifies becomes a shadow candidate. At the next
   snapshot 24 variants each "buy" $100 with Moonbot's fill model (price impact, 1% swap fee,
   network fee): take-profit 1.5x, 2x, 3x or half at 2x + half at 3x; stop 20% or 35%
   (filled at the snapshot price); time limit 15, 30 or 60 minutes; a rug writes the rest off
   at zero. The grid is a measuring stick, not a setting. Results per variant, plus a rug
   profile (peak multiple before the rug, minutes to peak and to rug), go into
   `sprint_study` in the Moonbot summary, which the ops repo receives every hour.
2. **Wallet watch.** The recorder reads the trades of every coin a Moonbot account holds every
   180 seconds (`watch_trades_every_s`), from the open positions in the Moonbot summaries.
   Moonbot journals `WALLET_ALERT` when the coin's creator or a scam-book wallet (ADR-071)
   sells. It does not act on it.

Neither part moves money, changes a Moonbot decision or adds a risk value, so the running
runs keep going (no settings version change, no archive). A replay of the run since its
start fills the study at once after the deploy.

## Consequences

- The owner can pick a quick-lane setup (or none) from measured results. The lane itself, a
  separate paper account with its own risk values, is a later change that needs the owner.
- An exit on `WALLET_ALERT` is also the owner's call (a new rule with a threshold).
- About 2.7 more GeckoTerminal calls a minute at 8 held coins; the rate limiter spaces them.
- Shadow results use one-minute snapshots: a coin that spikes and dies between two snapshots
  is not seen, and a rug is valued at zero although a slow dump sometimes leaves something.
