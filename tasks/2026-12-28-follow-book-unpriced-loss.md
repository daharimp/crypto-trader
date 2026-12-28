# 2026-12-28: Follow lane books unpriced coins as a full loss (ADR-098)

Owner's card, 2026-12-28 23:28 UTC. Finishes the open item in
`2026-12-25-follow-price-open-positions.md`.

- [x] Close a held coin at zero after 30 minutes of working feed without a price
- [x] Start the rule at the deploy, so the replayed run keeps its past
- [x] Tests in `tests/unit/test_meme_follow_unpriced.py`
- [ ] After deploy: DnULrLmZ and BKxkxeDg are closed with reason `unpriced`, same run start
