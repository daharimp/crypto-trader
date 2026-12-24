# 2026-12-24: Wallet-follow lane skips the smallest pools (ADR-093)

Found by the daily review of 2026-12-23.

- [x] Measure the lane's trades by pool size (EXP-2026-040)
- [x] Skip pools under $16,000, starting mid-run without rewriting the replayed run
- [x] Tests in `tests/unit/test_meme_follow_min_pool.py`
- [ ] Fake-price guard accepts a bad quote that repeats (D8Mhy3sn, Dec 18, a false +$1,215)
- [ ] Two positions from Dec 17 are still open past the 30-minute limit (DnULrLmZ, BKxkxeDg); exits
      only run when a price arrives
- [ ] After deploy: the lane still shows the same run start, closed trades and open positions
- [ ] After a week: compare the mean return per trade with the -0.11% before the floor
