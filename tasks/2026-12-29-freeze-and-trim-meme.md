# 2026-12-29: Freeze and trim the meme lanes (ADR-103)

Owner picked "Approve, freeze and trim" (UD-50, card, 2026-12-29 01:38 UTC). Paper only.

- [x] Moonbot v5: pools of at least $300,000 only
- [x] Retire Moonbot-500: checked archive first, then stop and remove its container
- [x] Freeze note in `configs/meme/follow.yaml` and the review rule in `CLAUDE.md`
- [ ] After deploy: `server-info.txt` lists moonbot-500 under "retired services" and Moonbot's log
      says its v4 run was archived
- [ ] 2027-02-28: pass-or-stop review of wallet-follow
