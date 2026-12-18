### Added
- Coded market-turned exit `turn_exit: stage` (ADR-089), off in every config (owner's card); EXP-2026-037.
- `position_check` facts for the AI on every open trade: entry setup, setup now, volume against vs with.
- Rules-only copies of spot-perps and the three $500 twins inside their own containers.

### Changed
- AI pullback on every AI bot: acting accounts drop to shadow 5 points behind their copy;
  main-hybrid graded against main-rules; Moonbots shadow once applied AI calls cost 5% of the start.
