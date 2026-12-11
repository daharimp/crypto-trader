# 2026-12-11: Auto-deploy uses the pulled service list (ADR-063 follow-up)

- [x] `reload_services` in common.sh, called after the pull and after a rollback
- [x] Integration test on a real local git repo (fails without the fix)
