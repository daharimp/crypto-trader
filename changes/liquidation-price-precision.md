### Fixed
- Perps `OPENED` events journal the liquidation price with six significant digits instead
  of cents, so sub-dollar coins (TRX, DOGE, XRP) show the real distance to liquidation in
  reviews and on the dashboard (ADR-065).
