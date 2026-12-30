# Do two warning flags mean a trade is broken? (EXP-2026-048)

- Status: done; the prompt change ships 2027-01-04
- Daily review of 2026-12-29: on full AI authority, main and degen closed four trades and banked
  part of one four times. Seven of those eight calls named two warning flags. Their rules-only copies
  held and ended 3 to 6 points ahead that day.
- Five versions on two accounts, 2020-2026: none passed (`research/EXP-2026-048-results.txt`).
- The AI's instructions no longer say that several flags mean the trade is invalidated (ADR-109), in the
  Monday release (ADR-107). Afterwards, compare its closes by AI version in the scoreboard.
