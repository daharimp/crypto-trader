# 2026-12-23: Moonbot buys one coin once (ADR-092)

Found by the 4-hourly health check: both Moonbots held one coin in all five slots.

- [x] Block repeat buys per token, not only per pool
- [x] Start the rule mid-run without rewriting the replayed run
- [x] Tests in `tests/unit/test_moonbot_one_buy_per_coin.py`
- [ ] After deploy: both accounts still show the same run start and open positions
