#!/usr/bin/env bash
# Weekly strategy audit (ADR-074): replay each paper bot's rules against a few alternatives
# and write data/reports/audit/weekly-<day>.{json,md}; the hourly status push copies them to
# the ops repo, where the weekly review reads them. Paper only: it changes no setting.
#
# Started in the background by every watchdog run, so no new cron line is needed. It runs
# when no report exists yet, on Mondays (UTC) when the newest report is over 5 days old, or
# on any day once the newest is over 8 days old (the server was down on Monday).
# Reason: it takes minutes, so it holds its own lock, never the shared ops lock, and the
# watchdog and deploys are never kept waiting.
source "$(dirname "$0")/common.sh"
trim_log weekly_audit.log
exec 8>"$OPS_STATE/weekly-audit.lock"
flock -n 8 || exit 0

folder=data/reports/audit

# AI scoreboard (ADR-105): once a UTC day, from the logs already on disk (seconds, no network).
# Report only: a failure alerts once a day, is retried after 6 hours and never stops the audit.
board="$folder/scoreboard.json" failed="$OPS_STATE/scoreboard-failed"
if [ ! -f "$OPS_STATE/deploy-hold" ] &&
  [ "$(date -u -r "$board" +%F 2>/dev/null || true)" != "$(date -u +%F)" ] &&
  [ -z "$(find "$failed" -mmin -360 2>/dev/null || true)" ]; then
  if docker compose run --rm -T cli audit scoreboard; then
    rm -f "$failed"
  else
    [ "$(date -u -r "$failed" +%F 2>/dev/null || true)" = "$(date -u +%F)" ] ||
      notify "AI scoreboard failed to run on the server (see weekly_audit.log)"
    touch "$failed"
  fi
fi

newest="$(ls -1t "$folder"/weekly-*.md 2>/dev/null | head -1 || true)"
due=no
if [ -z "$newest" ]; then
  due=yes
elif [ "$(date -u +%u)" = 1 ] && [ -n "$(find "$newest" -mmin +7200)" ]; then
  due=yes
elif [ -n "$(find "$newest" -mmin +11520)" ]; then
  due=yes
fi
[ "$due" = yes ] || exit 0
# Reason: a deploy on hold may be mid-reset (RUNBOOK); the audit waits for the next run.
[ -f "$OPS_STATE/deploy-hold" ] && exit 0

echo "$(date -u +%FT%TZ) weekly audit starting"
if ! docker compose run --rm -T cli audit weekly; then
  marker="$OPS_STATE/audit-failed"
  if [ ! -f "$marker" ] || [ -n "$(find "$marker" -mmin +1440)" ]; then
    touch "$marker"
    notify "weekly strategy audit failed to run on the server (see weekly_audit.log)"
  fi
  exit 1
fi
rm -f "$OPS_STATE/audit-failed"
echo "$(date -u +%FT%TZ) weekly audit done"
