# Do two warning flags mean a trade is broken? (EXP-2026-048)

- Status: research done; no bot change here
- Daily review of 2026-12-29: on full AI authority, main and degen closed four trades and banked
  part of one four times. Seven of those eight calls named two warning flags. Their rules-only copies
  held and ended 3 to 6 points ahead that day.
- Five versions on two accounts, 2020-2026: none passed (`research/EXP-2026-048-results.txt`).
- Next: stop telling the AI that several flags mean the trade is invalidated. That changes what a
  running bot is told, so it waits for the Monday release (ADR-107).
