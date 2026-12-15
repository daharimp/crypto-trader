### Fixed
- `main-500` and `degen-500` failed every cycle: their contract sizes (a mapping of Decimals)
  were saved in the run's settings record as-is and could not be written as JSON (ADR-075).
