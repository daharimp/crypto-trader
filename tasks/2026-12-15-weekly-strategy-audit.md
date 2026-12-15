# 2026-12-15: Weekly strategy audit (ADR-073)

- [x] Candle store that grows past Kraken's 720-candle window (`data/candles/kraken/`)
- [x] Rules-only replays through `PerpsSession` with an as-of feed; alternatives: stop width, no ladder, one coin fewer
- [x] Actual week vs rules-only replay (AI step and timing effect)
- [x] After-exit check of every closed trade (24h), rule exits included
- [x] Moonbot's week from its journal
- [x] Pre-registered pick rule: at most one proposal, never applied
- [x] `scripts/ops/weekly_audit.sh`, started by the watchdog, own lock, waits on a deploy hold
- [x] Tests: store, feed, variants, after-exit verdicts, the rule, end to end, the script
