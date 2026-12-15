# 2026-12-15: market intel for the AI panel (ADR-073)

- [x] Server collector `trader.intel.market` (Hyperliquid numbers, crowding, history)
- [x] Claude report reader (regime, bounce risk, calendar, coins, memes), trimmed and aged out
- [x] Panel: macro analyst facts + `intel` block for every model; never blocks a decision
- [x] `push_status.sh` copies `intel/latest.json` to `data/intel/claude-latest.json`
- [x] Scheduled Claude analyst task every 2 hours (outside the repo)
- [x] Add both feeds to `configs/ops/watchers.yaml` once ADR-072 (PR 104) is merged
