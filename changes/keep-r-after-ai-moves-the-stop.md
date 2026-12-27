### Fixed
- On paper accounts without a take-profit ladder (spot-perps and its $500 twin), the AI step keeps
  being asked about a position at 1R or more after it has tightened that position's stop, and may
  bank profit on it (ADR-096, EXP-2026-042).
