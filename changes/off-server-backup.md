### Added
- Off-server backup (ADR-104): the hourly status push also copies every finished paper run and
  the stored Kraken candles to `crypto-trader-ops`, once each, with checksums.
  `scripts/ops/restore_check.sh` proves the copies unpack and match, and can restore them.
- Outside heartbeat (ADR-104): `docs/operations/ops-repo-heartbeat.yml`, a GitHub Actions
  workflow for the ops repo that fails, so GitHub emails, when the server stops reporting.
