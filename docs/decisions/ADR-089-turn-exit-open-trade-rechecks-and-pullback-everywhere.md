# ADR-089: Coded turn exit (off), open-trade re-checks, and the AI pullback on every AI bot

- Status: accepted (paper only)
- Date: 2026-12-18
- Owner, 2026-12-18 04:56 UTC, on the architecture review's open gaps (no coded "market
  turned" exit; AI pullback only on main and degen): "resolve this".
- Owner's card, 2026-12-18 05:04 UTC: "Keep it off, the AI handles turns".
- Owner, 2026-12-18 05:04 UTC: "exit time should depend on the setup confidence current market
  conditions and be assesed throughout the open position against current market conditions
  not just blindly wait on the SL. maybe if sell/buy volume goes up it may invalidate".
- Amends ADR-087 (guard) and ADR-078 (Moonbot AI). No risk value changes.

## Context

ADR-087 gave main and degen full AI authority and a rules-only copy each; the AI loses that
authority once its account trails the copy by 5 points. The exit the owner described on
2026-12-17 ("exit and reposition in a good setup look at volume rsi and momentum") existed only
as prompt wording. The other AI-run bots (spot-perps, the three $500 twins, main-hybrid, both
Moonbots) had no copy and no pullback.

EXP-2026-037 (`research/run_exp037.py`, results in `research/EXP-2026-037-results.txt`)
replayed the exit as a rule on BTC, ETH and SOL with the live main, degen and spot-perps
configs: the setup check against the trend confirmed on 1-3 bars in a row, held while the close
stays beyond its 20- or 50-bar EMA; exit only, exit then re-enter on a later good setup, or
flip at once. 0 of 72 variants beat the plain trend rule in both 2020-10..2023 and
2024..2026-11; the least costly (3 bars, EMA 50) still gave up about a fifth of main's return.

## Decision

1. **Turn exit as a setting, off.** `turn_exit: stage` (`trader.perps.turn_exit`) exits a
   trade after 3 confirming bars against it and opens the turn side at the account's smallest
   size only on a later bar whose setup is "ok" again; the turn ends when the close crosses
   back through its 50-bar EMA or the trend rule agrees. No shipped config sets it (owner's
   card); a test keeps it that way.
2. **Open-trade re-checks for the AI.** Every position question carries `position_check`
   (`trader.perps.position_check`): the setup it opened on (sizing confidence and setup check,
   saved in `meta["entry_setup"]`), the same check now with and against the trade, the volume
   of the last 6 candles that closed against the trade over those that closed with it
   (Kraken's candles have no buy/sell split, so a candle's direction stands in), and flags.
   The prompt tells the model to close or bank and tighten when the trade is invalidated, and
   not to act on one flag alone. Nothing here moves a position; the AI's calls keep their
   checks (ADR-076 still limits non-full accounts below 1R).
3. **Pullback everywhere.**
   - New rules-only copies `spot-perps-rules`, `main-500-rules`, `degen-500-rules`,
     `spot-perps-500-rules` run inside their account's own container (`COMPANIONS`), so the
     1 GB server needs no new service. A copy never stops its host and sends no alerts.
   - `main-hybrid` is graded against `main-rules` (same config).
   - The guard compares equities of the same bar only, and runs again after each cycle.
     A full-authority account falls back to the ADR-059/076 limits (as before); an acting
     account without full authority falls back to `shadow` (asks and is graded, changes
     nothing), for the rest of the run, at 5 points behind.
   - Moonbots: no copy (a second engine would double the container's memory). Each applied AI
     exit or skip records the dollars it affected; at grading, a rise afterwards adds to
     `ai_cost_usd`, a fall subtracts. Once the cost reaches 5% of the starting balance the AI
     only shadows from that moment. Moonbot replays its run from the start on every restart,
     so the same moment is reached again without saving anything.

## Consequences

- The four new copies log `perps:<name>:missing` (warn) until their first bar closes.
- The guard's baseline for the new accounts is taken at the first bar both have.
- Moonbot's pullback reads the whole run, so a run whose AI calls already cost 5% switches to
  shadow at deploy.
