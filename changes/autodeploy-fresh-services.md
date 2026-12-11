### Fixed
- Auto-deploy re-reads the paper service list after pulling (and after a rollback), so a commit
  that removes a service no longer fails with "no such service" and rolls back (ADR-063).
