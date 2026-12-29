# 2026-12-29: Switch each bot's AI mode at any time (owner, ADR-106)

- [x] `rules`, `exits` and `full` per account, taken up at the next cycle (`trader/perps/ai_mode.py`)
- [x] Telegram `/ai`, the pull-back alert with its command, true mode in the status lines
- [x] Dry run on every account's saved state: identical to main without a command
- [x] `limited` can be chosen; UD-51 (main and degen `full`) shipped in `configs/ai_modes.yaml`
- [ ] After deploy: send `/ai` and check that all 7 bots report their mode, main and degen `full`
