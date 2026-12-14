# 2026-12-14: Liquidation price journaled with significant digits

- [x] `OPENED.liquidation_price` uses `price_text()` (six significant digits), not cents (ADR-065)
- [x] Tests: sub-dollar, tiny, large and zero prices; an `OPENED` event on a sub-dollar coin
