# 2026-12-29: Off-server backups and a heartbeat outside the server (ADR-104)

Owner request, card "Approve the cleanup" (2026-12-29 01:38 UTC).

- [x] Copy finished runs and Kraken candles to the ops repo (`backup_data.sh`, `backup_tool.py`)
- [x] Size limits, no secrets, and a failed backup never stops the status push
- [x] Manifest with checksums and `restore_check.sh`
- [x] Heartbeat workflow file, tested against a stand-in for the GitHub API; RUNBOOK 8d
- [ ] Install the workflow in `crypto-trader-ops` from the owner's account and run it once
- [ ] After the first full copy: run `restore_check.sh` on a fresh clone of the real ops repo
