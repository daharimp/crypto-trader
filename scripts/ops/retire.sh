#!/usr/bin/env bash
# Retire paper services for good (ADR-103). `docker compose up` leaves the container of a
# service that was removed from docker-compose.yml running, so this ends it without a manual
# step: archive the run and check the copy, stop the container, archive again (its last
# seconds), then remove the container. Any archive failure leaves the container in place,
# alerts, and is tried again on the next run. It does nothing once the container is gone.
# Runs at the start of every watchdog run.
source "$(dirname "$0")/common.sh"
take_lock 120

RETIRED_SERVICES=(moonbot-500)
PROJECT="${COMPOSE_PROJECT_NAME:-crypto-trader}"

# Reason: the archive command lives in the image, so act only on the commit it was built from.
deployed="$(cat "$OPS_STATE/deployed-sha" 2>/dev/null || true)"
[ -n "$deployed" ] && [ "$deployed" = "$(git rev-parse HEAD 2>/dev/null || true)" ] || exit 0

archive_run() {
  case "$1" in
    moonbot-500) docker compose run --rm -T cli meme moonbot archive --account 500 </dev/null ;;
    *) echo "no archive command for $1"; return 1 ;;
  esac
}

# Why an archive failure leaves the service where it is. Reason: after a failed final archive
# the bot is already stopped when the next run's first archive fails, so ask Docker.
archive_problem() {
  local running
  if ! running="$(docker ps -q --filter "label=com.docker.compose.project=$PROJECT" \
    --filter "label=com.docker.compose.service=$1")"; then
    echo "its run was not archived, and its container could not be checked"
  elif [ -n "$running" ]; then
    echo "its run was not archived, so it is still running"
  else
    echo "it is stopped, but its final archive failed, so its container is kept"
  fi
}

# Alert now, then at most every 6 hours for the same problem (the marker holds its text), so a
# move to another phase is told at once.
failed() {
  local marker="$OPS_STATE/retire-failed-$1"
  if [ "$(cat "$marker" 2>/dev/null || true)" != "$2" ] || [ -n "$(find "$marker" -mmin +360)" ]; then
    echo "$2" >"$marker"
    notify "could not retire $1: $2. It will try again."
  fi
}

for svc in "${RETIRED_SERVICES[@]}"; do
  # Reason: after a rollback the service is listed again; never stop a current service.
  [[ " ${PAPER_SERVICES[*]} " != *" $svc "* ]] || continue
  # Reason: Compose refuses a service that is no longer in its file, so find it by label.
  ids="$(docker ps -aq --filter "label=com.docker.compose.project=$PROJECT" \
    --filter "label=com.docker.compose.service=$svc")" || continue
  [ -n "$ids" ] || continue
  if ! out="$(archive_run "$svc" 2>&1)"; then
    echo "$out"
    failed "$svc" "$(archive_problem "$svc")"
    continue
  fi
  # shellcheck disable=SC2086  # one id per word
  if ! docker stop -t 60 $ids >/dev/null; then
    failed "$svc" "its container did not stop"
    continue
  fi
  if ! out="$(archive_run "$svc" 2>&1)"; then
    echo "$out"
    failed "$svc" "$(archive_problem "$svc")"
    continue
  fi
  # shellcheck disable=SC2086
  if ! docker rm $ids >/dev/null; then
    failed "$svc" "it is archived and stopped, but its container was not removed"
    continue
  fi
  rm -f "$OPS_STATE/retire-failed-$svc"
  line="$(printf '%s\n' "$out" | tail -n 1)"
  mkdir -p data/ops
  echo "$(date -u +%FT%TZ) $line" >>data/ops/retired.txt
  notify "$svc is retired: $line; container stopped and removed"
done
