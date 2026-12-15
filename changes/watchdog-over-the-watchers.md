### Added
- Watchdog over the watchers (ADR-072): the 15-minute health check now alerts when a bot runs
  old settings or the wrong starting balance or coin list, when a flat bot stops trading, when
  Moonbot stops updating, when a scheduled feed (status push, daily review, 4-hourly health
  check, AI macro view; listed in `configs/ops/watchers.yaml`) goes silent, and when a retired
  bot's container is still running. `health.json` gains a `watchers` block.
