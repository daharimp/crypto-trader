#!/usr/bin/env bash
# Prove the off-server backup (ADR-104) can be used: unpack every archive in a checkout of
# crypto-trader-ops and compare each file with the manifest. Works on any computer with python3.
#   restore_check.sh [ops-repo-folder] [--only TEXT] [--to NEW-FOLDER]
# --to also writes the files there, laid out like data/; it never overwrites a file.
set -euo pipefail
repo="${OPS_REPO_DIR:-$HOME/crypto-trader-ops}"
if [ $# -gt 0 ] && [ "${1#--}" = "$1" ]; then repo="$1"; shift; fi
exec python3 -I "$(dirname "$0")/backup_tool.py" verify "$repo" "$@"
