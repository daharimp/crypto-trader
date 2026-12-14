# 2026-12-14: Meme coin data recorder on Solana (owner request, ADR-066)

- [x] Read-only `trader.meme` package: GeckoTerminal, DexScreener and RugCheck parsers
- [x] `trader meme record|status`, `meme-recorder` service, settings in `configs/meme/recorder.yaml`
- [x] Watchdog: expected container and a 20-minute staleness alert
- [x] Tests: parsers, recorder cycle, restart, capacity, down feed, gzip, health, no keys or signing
- [x] First-hour fix: GeckoTerminal pacing and HTTP status in failure lines
- [ ] After a week of data: smart-wallet scores and scam-wallet graph
- [ ] Paper meme bot (risk values wait for the owner)
