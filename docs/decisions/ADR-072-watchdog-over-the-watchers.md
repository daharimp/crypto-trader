# ADR-072: Watchdog over the watchers

- Status: accepted (ops only, paper only)
- Date: 2026-12-15
- Owner request: "Yes build all 6" (item 6: check that every feed actually ran and the bots
  are trading, and ping the owner when something is silent)

## Context

The 15-minute health check (ADR-047) asks whether each container runs and each bot cycled
recently. On 2026-12-15 the bots restarted at $2,500 on old code instead of the new
$10,000 runs (ADR-071). Every container was up and every bot cycled, so nothing alerted;
the mix-up was found by hand. The same blind spot covers scheduled jobs: if the daily review,
the 4-hourly health check or the AI macro refresh stops, nobody is told. A retired bot's
leftover container (the spot `paper` service) can also keep running unnoticed.

## Decision

`trader ops health` (run by `scripts/ops/watchdog.sh` every 15 minutes) adds read-only
checks in `trader.ops.watchers`, alerting through the same de-duplicated `ALERT_WEBHOOK_URL`
path, and writes a `watchers` block into `health.json`:

1. **Right run.** Each running perps account's saved run must match its config on disk:
   `config_version` = the file's `version`, `start_equity_usd` = `starting_collateral_usd`,
   and the same coin list. Moonbot's saved settings version must match `moonbot.yaml`, and
   when it holds nothing, equity minus realised P&L must be within 2% of its starting
   balance. Any mismatch is an `alert`: "runs settings v13 but the repo has v14" means old
   code; a wrong starting balance means the run needs an archive and reset, which stays the
   owner's call.
2. **Still trading.** A flat bot (no open positions) that has not opened, closed or taken
   profit for longer than its `quiet_hours` gets a `warn`. A bot holding positions is never
   "quiet", and a fresh run gets one full period first.
3. **Moonbot alive.** Its summary is rewritten every 30 s poll; 20 minutes without one alerts.
4. **Feeds.** `configs/ops/watchers.yaml` lists every scheduled job and how often it must
   report. A server feed (`where: data`) is a file under `data/` (a JSON time field or the
   file's mtime). A cloud feed (`where: ops_repo`) is the newest commit on the
   crypto-trader-ops `origin/main` touching a path prefix; the watchdog saves
   `git log --name-only` of the server's clone (kept fetched by the hourly status push) to
   `data/ops/ops-repo-log.txt` for the check. Late = `alert`; never seen yet = `warn`; clone
   unreadable = `alert`.
5. **Unexpected containers.** A running compose service that is not a current service (and
   not `cli`/`builder`/`live`, which are reported elsewhere) is a `warn` with the command to
   remove it.

The cloud side watches the server back: the 4-hourly health check already flags a
`health.json` older than two hours, so a server whose watchdog stops is still caught.

Feeds at first: hourly status push (2.5h), daily review (27h), AI macro view (4h). Threads
that add a scheduled job add its entry to the same file. The 4-hourly health check commits
nothing, so it can be watched only once its prompt (changeable by the owner on claude.ai)
writes `heartbeats/health-check.txt`; the entry is ready, commented out, in the file.

## Consequences

- The 2026-12-15 restart on old code would have alerted within 15 minutes.
- Nothing here can restart, reset or change anything; it reads files only.
- A new scheduled job without an entry in `watchers.yaml` is not watched.
- A config edit that bumps `version` alerts until the bot restarts on it (auto-deploy restarts
  the paper services; the change is then journalled as `SETTINGS_CHANGED`, ADR-056). That
  is the intended nudge: until then the bot runs the old settings.
