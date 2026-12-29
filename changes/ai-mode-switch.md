### Added
- Telegram `/ai` (ADR-106): lists each paper perps bot's true AI mode, any pull-back and the gap
  to its rules-only copy; `/ai <bot|all> <rules|exits|full>` changes it with no reset or redeploy.
  Without a command nothing changes.
- An alert when the 5-point guard pulls the AI back, with the command that turns it back on.

### Fixed
- The start alert, `trader perps paper status` and the dashboard show the AI mode a run really
  has, not the one in its config.
