### Added
- `trader audit weekly` (ADR-074): replays each paper perps account's rules over stored Kraken
  candles against a few alternatives (stop 0.75x/1.25x, no ladder, one coin fewer), measures
  what the AI step changed this week (actual minus rules only), checks every closed trade's
  next 24 hours after the exit, summarises Moonbot's week, and proposes at most one change by
  a pre-registered rule. Writes `data/reports/audit/weekly-<day>.{json,md}`. Proposes only;
  applies nothing.
- `scripts/ops/weekly_audit.sh`: started by the watchdog, runs about once a week on Mondays
  (UTC) under its own lock.
