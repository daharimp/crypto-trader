# 2026-12-25: Wallet watch keeps pricing open follow positions (ADR-094)

Found by the daily review of 2026-12-24. Fixes the cause of the "still open past the 30-minute
limit" item in `2026-12-24-follow-min-pool-size.md`.

- [x] Find why three positions outlived the time limit (a restart emptied the watch's coin list)
- [x] Price the lane's open positions first, read from its summary file
- [x] Tests in `tests/unit/test_meme_watch_open_positions.py`
- [ ] After deploy: DnULrLmZ and BKxkxeDg close at a fresh price; if DexScreener no longer lists
      them, decide how to book a coin without a price
