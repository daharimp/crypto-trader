### Fixed
- The health check and the leftover-container watcher now expect the wallet-follow lane's `meme-watch` and `follow` services (PR 126 added them to the deploy list only, so the watchdog called them leftovers). A new test keeps the health check's service list equal to the deploy script's.
