# Market intel: hourly refresh without an AI request (2026-12-17)

- [x] Find why `state/market-intel.json` stopped at 16:07 UTC (refresh tied to AI requests).
- [x] `trader.intel.refresh.refresh_if_stale`, called from every perps main loop, with a lock.
- [x] Tests: `tests/unit/test_intel_refresh.py`.
- [x] ADR-073 amendment.
- [ ] After deploy: ops repo `state/market-intel.json` has a new `as_of_utc` every hour.
