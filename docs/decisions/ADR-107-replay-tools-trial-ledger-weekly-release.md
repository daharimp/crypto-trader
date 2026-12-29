# ADR-107: Replay tools, a trial ledger and a weekly release

- Status: accepted (research and process only)
- Date: 2026-12-29
- Source: owner, card "Approve the measurement and backup cleanup?", answered "Approve the
  cleanup" (2026-12-29 01:38 UTC), no trade changes. 01:39 UTC: "Focus on leverage trading like
  in jupiter", so the tools cover main, degen and spot-perps.

## Context

An audit on 2026-12-29 found three things that slow learning down or make it unreliable:

- Seven reviews could not get candles for a test. Exchange APIs are blocked in the cloud
  container, but the storage bucket of Binance's public archive is reachable.
- 38 studies had read 2024-2026 prices, there was no single list of them, and no period was kept
  unread. Some "passes" on that window are luck.
- Nine changes to what the AI is asked or allowed went live in 12 days, so no result can be tied
  to one version.

## Decision

1. `research/fetch_history.py` downloads candles and funding, checks every file's SHA-256 and
   resumes.
2. `research/replay_bot.py` replays a bot as configured today against named setting changes and
   prints pass or fail against a rule shown before the run. `--loss-limit P` finds the largest
   bet size whose replayed worst drop stays under P% in both long windows. It wraps the
   EXP-2026-045 replay; the trading package is unchanged.
3. `experiments/LEDGER.md` lists every test. 2024-2026 is called reused. Prices from 2027-01-01
   on are sealed and opened once per candidate; the replay command enforces and records that.
4. AI and strategy changes to running perps bots ship together on Mondays (UTC); bug, safety and
   owner-requested changes any time. Each is noted in `docs/operations/perps-releases.md`.

## Check

The command reproduces the EXP-2026-045 base: main dev 162.5%/yr with a 70.5% drop, hold 105.7%
and 79.8%; degen dev 161.2% and 90.4%, hold 2.7% and 95.1%. That test used 8-16% of equity a
trade. Since ADR-102 the files say 4-8%, so the same numbers now need `--change "old:size=2"`.

## Limits

- The replay leaves out the AI step, chart-based TP1, the small reversal flip and funding, and it
  refuses a change to those settings instead of printing the same numbers twice.
- The seal is a rule plus a check in one command. Another script can still read 2027 prices, and
  the weekly audit (ADR-074) reads the last 84 days by design. Its proposals have therefore seen
  those weeks.
- A replayed drop is past data at bar closes. A future one can be larger.

## Consequences

No stop, size, leverage, ladder or loss limit changes and no run is reset. Undo: revert this commit.
