#!/usr/bin/env bash
# Off-server backup (ADR-104): copy finished paper runs (data/archive) and the stored Kraken
# candles to the private ops repo. push_status.sh starts it after a status push that worked.
#
# Reason: it builds its commit beside the clone (own index, no checkout, HEAD untouched) and
# pushes that commit directly, so a slow, failed or killed backup leaves nothing behind that
# the next status push would carry.
tool="$(cd "$(dirname "$0")" && pwd)/backup_tool.py"
source "$(dirname "$0")/common.sh"
exec 8>"$OPS_STATE/backup.lock"
flock -n 8 || exit 0
stage="$OPS_STATE/backup-stage"
rm -rf "$stage" && mkdir -p "$stage/out"
trap 'rm -rf "$stage"' EXIT
g() { git -C "$OPS_REPO_DIR" "$@"; }

stage_new() {
  # Reason: what is already copied is read from the pushed branch; if git cannot say, stop,
  # because an empty answer would copy everything again.
  g ls-tree -r --name-only origin/main -- backups candles >"$stage/existing" || return 1
  local f
  for f in backups/manifest.jsonl candles/manifest.json; do
    : >"$stage/${f##*/}"
    if grep -qxF "$f" "$stage/existing"; then
      g show "origin/main:$f" >"$stage/${f##*/}" || return 1
    fi
  done
  # shellcheck disable=SC2086  # BACKUP_ARGS is a list of options
  timeout 900 nice -n 10 python3 -I "$tool" pack --data "$REPO/data" --out "$stage/out" \
    --existing "$stage/existing" --run-manifest "$stage/manifest.jsonl" \
    --candle-manifest "$stage/manifest.json" --problems "$stage/problems" ${BACKUP_ARGS:-}
}

push_new() {
  export GIT_INDEX_FILE="$stage/index"
  local f blob tree commit
  g read-tree origin/main || return 1
  while IFS= read -r -d '' f; do
    blob="$(g hash-object -w --no-filters "$stage/out/$f")" || return 1
    g update-index --add --cacheinfo "100644,$blob,$f" || return 1
  done < <(find "$stage/out" -type f -printf '%P\0')
  tree="$(g write-tree)" || return 1
  commit="$(g -c user.name="crypto-trader server" -c user.email="ops@localhost" \
    commit-tree "$tree" -p origin/main -m "backup $(date -u +%FT%TZ)")" || return 1
  timeout "${BACKUP_PUSH_TIMEOUT:-600}" git -C "$OPS_REPO_DIR" push --quiet origin "$commit:refs/heads/main"
}

problem=""
if ! stage_new; then
  problem="could not prepare the copies"
else
  problem="$(head -5 "$stage/problems" | paste -sd ';' -)"
  if [ -n "$(find "$stage/out" -type f -print -quit)" ]; then
    # One more try on the newest main, in case a review was committed in between.
    if push_new || { g fetch --quiet origin main && push_new; }; then
      echo "$(date -u +%FT%TZ) backup pushed: $(find "$stage/out" -type f | wc -l) files"
    else
      problem="the push to crypto-trader-ops failed (status pushes are not affected)"
    fi
  fi
fi

# Alert on a new or changed problem and weekly while it lasts; say so once it is gone.
marker="$OPS_STATE/backup-problem"
if [ -z "$problem" ]; then
  if [ -f "$marker" ]; then notify "off-server backup is fine again"; rm -f "$marker"; fi
  exit 0
fi
echo "$problem"
if [ "$(cat "$marker" 2>/dev/null)" != "$problem" ] || [ -n "$(find "$marker" -mmin +10080)" ]; then
  printf '%s\n' "$problem" >"$marker"
  notify "off-server backup: $problem. Log: $OPS_STATE/push_status.log"
fi
exit 1
