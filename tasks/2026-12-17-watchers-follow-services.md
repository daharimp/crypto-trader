# 2026-12-17: Health check expects the follow lane's services

The 07:17 UTC status push called `meme-watch` and `follow` leftover containers: PR 126 put
them in the deploy list (`PAPER_SERVICES`) but not in the health check (`EXPECTED_SERVICES`).

- [x] Add both services to `EXPECTED_SERVICES`
- [x] Test that the health check's list equals the deploy script's list
