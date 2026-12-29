### Added
- Telegram `/wait N` sets how long proposals wait for a tap (0 = no wait: the owner is told and
  the AI-confidence threshold decides at once); `/settings` shows wait, threshold and pending
  (ADR-088).
- A `/wait 0` trade is checked against its stop on its whole first bar, like any normal open, and
  its entry facts are recorded on that bar (ADR-088, ADR-089).
