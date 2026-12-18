### Fixed
- main-hybrid stopped cycling when `data/approvals` was created by Docker as root: approval file
  errors now journal `APPROVAL_FAILED`, skip the entry (no trade) and let the cycle finish; the
  ops scripts create the folder as the server user before starting services (ADR-088).
