# 2026-12-15: Alert when a bot or feed goes silent (owner request, "Yes build all 6", item 6)

- [x] Check each bot's saved run against its config (version, starting balance, coins) and Moonbot's
- [x] Warn when a flat bot has not traded for its quiet limit
- [x] Check every scheduled feed in `configs/ops/watchers.yaml` (server files and ops-repo commits)
- [x] Warn on running containers that are not current services (retired spot `paper`)
- [x] Watchdog saves the ops repo's git log for the check; RUNBOOK 8c; ADR-072
- [ ] 4-hourly health check writes `heartbeats/health-check.txt` (owner edits its prompt on claude.ai), then uncomment its entry
- [ ] Market intel and weekly audit threads add their feed entries when their jobs land
