### Fixed
- Saved perps state now names each open position's live stop (`stop_price`), so accounts without a take-profit ladder (spot-perps, spot-perps-500) no longer look stopless to the intel report and dashboard. The health check now flags any single position saved without a stop (critical), not only an account whose config has none.
