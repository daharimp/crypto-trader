### Changed
- Main, degen and spot-perps restart at $10,000 on BTC, ETH, SOL, XRP, ZEC and HYPE, each
  position 8-16% of equity by setup score, 50% daily loss limit (ADR-071, UD-40/41/42).
- AI step: hourly calls graded after 24 hours, calls of one bar decided by one move count
  once in its memory, and it is told how often it already banked a position (ADR-070).
- The spot paper bot (`paper` service) is retired; `perps` now builds the image (ADR-071).
