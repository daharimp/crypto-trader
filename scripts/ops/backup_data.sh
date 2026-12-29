#!/usr/bin/env bash
# Off-server backup (ADR-104): copy finished paper runs (data/archive) and the stored Kraken
# candles to the private ops repo. push_status.sh starts it after a status push that worked.
#
# Reason: it builds its commit beside the clone (own index, no checkout, HEAD untouched) and
# pushes that commit directly, so a slow, failed or killed backup leaves nothing behind that
# the next status push would carry. New git objects go to the staging folder, not the clone, so
# hourly retries of a failing push do not fill the disk; the clone gets them with its next fetch.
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
    --candle-manifest "$stage/manifest.json" --problems "$stage/problems" \
    --cache "$OPS_STATE/backup-hashes.json" --complete "$stage/complete" ${BACKUP_ARGS:-}
}

# Reason: a subshell, so these settings never reach the fetch below.
push_new() (
  mkdir -p "$stage/objects"
  objects="$(cd "$OPS_REPO_DIR" && cd "$(git rev-parse --git-path objects)" && pwd)" || return 1
  export GIT_INDEX_FILE="$stage/index"
  export GIT_OBJECT_DIRECTORY="$stage/objects" GIT_ALTERNATE_OBJECT_DIRECTORIES="$objects"
  local f blob tree commit
  g read-tree origin/main || return 1
  while IFS= read -r -d '' f; do
    blob="$(g hash-object -w --no-filters "$stage/out/$f")" || return 1
    g update-index --add --cacheinfo "100644,$blob,$f" || return 1
  done < <(find "$stage/out" -type f -printf '%P\0')
  tree="$(g write-tree)" || return 1
  commit="$(g -c user.name="crypto-trader server" -c user.email="ops@localhost" \
    commit-tree "$tree" -p origin/main -m "backup $(date -u +%FT%TZ)")" || return 1
  # Reason: pushed by address, not as "origin", so git does not point origin/main at a commit
  # that the clone does not hold yet.
  timeout -k 10 "${BACKUP_PUSH_TIMEOUT:-600}" git -C "$OPS_REPO_DIR" \
    push --quiet "$(g remote get-url --push origin)" "$commit:refs/heads/main" 8>&-
)

# Reason: 8>&- so no git helper left running can keep the backup lock.
fetch_main() {
  timeout -k 10 "${BACKUP_FETCH_TIMEOUT:-120}" git -C "$OPS_REPO_DIR" fetch --quiet origin main 8>&-
}

# One problem per line. When not everything was looked at, last time's problems still stand.
marker="$OPS_STATE/backup-problem"
problems="$stage/problems"
: >"$problems"
push_failed="the push to crypto-trader-ops failed (status pushes are not affected)"
not_prepared="could not prepare the copies"
if ! stage_new; then
  echo "$not_prepared" >>"$problems"
elif [ -n "$(find "$stage/out" -type f -print -quit)" ]; then
  # One more try on the newest main, in case a review was committed in between.
  if push_new || { fetch_main && push_new; }; then
    echo "$(date -u +%FT%TZ) backup pushed: $(find "$stage/out" -type f | wc -l) files"
  else
    echo "$push_failed" >>"$problems"
  fi
fi
if [ ! -f "$stage/complete" ] && [ -f "$marker" ]; then
  grep -vxF -e "$push_failed" -e "$not_prepared" "$marker" >>"$problems" || true
fi
sort -u -o "$problems" "$problems"

# Alert on every new problem and weekly while any lasts; say so once all are gone.
if [ ! -s "$problems" ]; then
  if [ -f "$marker" ]; then notify "off-server backup is fine again"; rm -f "$marker"; fi
  exit 0
fi
cat "$problems"
if [ ! -f "$marker" ] || [ -n "$(find "$marker" -mmin +10080)" ]; then
  cp "$problems" "$stage/tell"
else
  grep -vxF -f "$marker" "$problems" >"$stage/tell" || true
  # Reason: keep the time of the last alert, so the weekly reminder is not put off.
  touch -r "$marker" "$stage/alerted"
fi
cp "$problems" "$marker"
if [ -s "$stage/tell" ]; then
  text="$(head -5 "$stage/tell" | paste -sd ';' - | sed 's/;/; /g')"
  more=$(($(wc -l <"$problems") - $(head -5 "$stage/tell" | wc -l)))
  if [ "$more" -gt 0 ]; then text="$text (and $more more)"; fi
  notify "off-server backup: $text. Log: $OPS_STATE/push_status.log"
else
  touch -r "$stage/alerted" "$marker"
fi
exit 1
