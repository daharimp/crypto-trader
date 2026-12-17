### Added
- ADR-083: AI technical analyst on the panel, in shadow mode. Code computes an indicator menu
  per coin (`trader.perps.ta_menu`: RSI, ATR, ADX, MACD, EMAs, Bollinger, VWAP, volume
  profile, swing levels, range, funding, OI, order-book depth and liquidity walls); a free
  model picks the indicators that matter, reads each coin, and may ask for other look-backs.
  Reads are journaled (`TA_READ`) and graded (`TA_READ_GRADED`), with a per-indicator record.
- Market intel: `liquidity_walls`, the biggest resting bid/ask clusters within 8% (Hyperliquid).

### Changed
- `Bar` carries candle volume (optional, 0 when absent).
