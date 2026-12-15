### Fixed
- Perps `OPENED` events journal the stop each position opens with (`stop_price`), and the
  per-trade review facts carry it as `stop_at_entry` (estimated from the stop setting for
  older trades), so the free reviewer stops calling untouched stops "missing" (ADR-068).
