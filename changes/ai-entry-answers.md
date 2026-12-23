### Fixed
- AI re-entries need the coin's last trade that day to have won; an earlier win no longer allows
  a re-entry after a stop-out (ADR-090, EXP-2026-038).
- On a flip bar the AI's answer about the new entry is used instead of being dropped as
  "repeated coin", so a valid skip counts (ADR-090).
