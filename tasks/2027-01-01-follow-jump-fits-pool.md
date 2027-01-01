# 2027-01-01: Stop wallet-follow booking a fake price that repeats (daily review, ADR-111)

- [x] Check a repeated jump against the pool's size
- [x] Count a refused quote as no price, so the coin ends as a full loss, not at a stale price
- [x] Test with the two fake sales of 2026-12-18 and 2026-12-31
- [ ] Owner: keep the fake $4,955 in the run, or correct the account from 2026-12-31 15:40 UTC
- [ ] 2027-02-28 review: leave out 9EhZgQNJ
