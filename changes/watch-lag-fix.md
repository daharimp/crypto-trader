### Fixed
- Wallet watch fell ~25 minutes behind on its first night (3,171 reads queued): it now reads only trade-like transactions, mutes bot-like wallets (over 60 trades an hour, kept off the follow list), drops reads older than 20 s, and records each trade's lag; the follow lane skips buys seen more than 30 s late (ADR-085).
- The follow lane archives its run under `data/archive/follow/` on a settings version change and starts anew, as Moonbot does (it used to refuse to start).
- Fixed a test that started failing two hours after its fixed start time (the coin's age came from the fixture clock while the trade times came from the wall clock).
