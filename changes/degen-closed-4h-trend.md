### Changed
- Degen and degen-500 read their 4h trend from closed 4h candles only (`trend_read: closed`), so
  one hourly close no longer flips a position (ADR-091, EXP-2026-039).
