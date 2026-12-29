# ADR-104: Off-server backup of finished runs and candles, and an outside heartbeat

- Status: accepted (no trade changes)
- Date: 2026-12-29
- Asked by: owner, 2026-12-29 01:38 UTC, card "Approve the cleanup": "Adds one scoreboard,
  version stamps, weekly AI and strategy releases, same-day tests, and full off-server backups.
  No trade changes." This ADR covers the backups.

## Context

The hourly status push (ADR-047) copies current state, logs and reports to the private
`crypto-trader-ops` repo. Finished runs (`data/archive`) and the stored Kraken candles
(`data/candles/kraken`, ADR-074) existed only on the server. Kraken serves just the latest 720
candles, so older ones cannot be fetched again. And every alert starts on the server, so a dead
server says nothing.

## Decision

**Backup.** After a status push that worked, `push_status.sh` runs `backup_data.sh`:

- Every folder with files under `data/archive` (perps, moonbot, moonbot-500, follow, and the
  hand-moved spot runs) becomes one `backups/<path>.tar.gz`, once nothing in it has changed for
  an hour. It is unpacked and compared before it is pushed. Copies are never changed or deleted;
  a folder whose content changes later gets a second copy (`.r2`). File hashes are remembered on
  the server, so an unchanged file is not read again each hour.
- Candles go to `candles/kraken/` as plain JSON, each file at most every 6 days and only if it
  changed. Plain, because git then stores mainly the new rows: two weekly versions of a 580 KB
  test file took 230 KB after git's repack, against 221 KB for one gzip.
- `backups/manifest.jsonl` (one line per archive) and `candles/manifest.json` hold SHA-256
  checksums. `restore_check.sh` unpacks and compares everything, and can restore it.
- Limits: 45 MB per file (GitHub warns at 50, refuses at 100), 20 MB per push, 1 GB in
  `backups/`. A skipped file or a full `backups/` alerts.
- The commit is built with its own index and pushed directly, without touching the clone's
  branch. A failed, slow or killed backup therefore leaves no commit for the next status push to
  carry and adds nothing to the clone's disk use, and it runs after the shared ops lock is
  released, so deploys do not wait.

**Left out on purpose.** Only those two folders are read. `data/approvals` (approval tokens) and
`.env` are never copied. Inside a run folder only `.json`, `.jsonl`, `.csv`, `.md` and `.txt`
files are taken; names that look like secrets, and links, are left out and reported. File
contents are not scanned. Raw meme recorder data (`data/meme`) is too large for a git repo, so
it still exists only on the server.

**Heartbeat.** `docs/operations/ops-repo-heartbeat.yml` is a GitHub Actions workflow for the ops
repo. Every 2 hours it fails, and GitHub emails, when the newest server `status` commit or
`health.json`'s `generated_utc` is over 3 hours old. Commits by reviews do not count. It looks at
its own failed runs: one failure when either signal goes silent, then one a day; the runs in between
pass with a warning. It has read-only permissions, no secrets, no checkout and no third-party action.

## Consequences

- An outage is noticed 3 to 5 hours after the last push, plus any GitHub schedule delay. Hourly
  runs would cut up to an hour and double the roughly 370 Actions minutes a month.
- While an outage lasts, most runs show green with a warning, so the Actions tab alone does not
  prove the server is up.
- If GitHub is down or the account's Actions minutes run out, the heartbeat is silent too.
- The backup shares the GitHub account with the code. It protects against losing the server, not
  the account.
