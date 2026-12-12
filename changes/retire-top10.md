### Added
- `trader perps paper close-all`: close a stopped paper account's positions at the last saved
  bar's close, journaled (ADR-063).

### Changed
- Retired the top10 paper bot service: removed from compose, auto-deploy, the health check and the reviews;
  its AI budget goes to main, degen and spot-perps (owner, ADR-063).
