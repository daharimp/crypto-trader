### Fixed
- Market intel numbers (`state/market-intel.json`) refresh every UTC hour from the perps main loops instead of only when the AI is asked something, so they no longer go stale while the bots are flat (ADR-073 amendment).
