# 2026-12-18: Follow lane holds one-quote price jumps

The Dec 17 daily review found a fake +$52,883 "rug" win booked at 19:30 UTC, after PR 129.
One quote said $433.95 for a coin bought at $0.0000129. That quote alone filled all three
take-profit steps.

- [x] Hold a price more than `max_tick_jump_x` (20) times the last one until the next quote confirms it
- [x] A held quote with a collapsed pool still closes the position as a rug, at the last good price
- [x] Journal held quotes as `PRICE_HELD`
- [x] Tests: the Dec 17 quote, a confirmed jump, a 5.5x move, a rug on a held quote
- [x] ADR-085 amendment
