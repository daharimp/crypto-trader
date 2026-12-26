# ADR-095: The AI is not asked about a coin the account is too small to open

- Status: accepted (paper only)
- Date: 2026-12-26
- Source: daily scheduled review of 2026-12-25.

## Context

The main and degen $500 twins open whole contracts only (ADR-075). Half an ETH at about $1,590
needs about $79 of collateral at the 10x cap, and a position may post at most 24% of equity, so
below about $331 of equity every ETH entry is refused with `PERP_BELOW_ONE_CONTRACT`. The AI panel
was asked first, on every bar, because the entry stayed due. Those answers could change nothing,
they were graded, and they used the shared $1 a day AI budget ($0.97 spent on 2026-12-25). When
that budget runs out, every bot's AI drops to the free models until midnight UTC (ADR-086).

## Evidence (EXP-2026-041, `research/run_exp041.py`, `research/EXP-2026-041-results.txt`)

The two accounts' own journals, runs since 2026-12-17 and 18, to 2026-12-26 00:04 UTC:

- 2026-12-25: 30 of the 33 entries the AI was asked about could not carry one contract. 23 of the
  30 bars it was asked on had no other reason to ask.
- Whole run: 50 of 122 entries, and 39 of 113 bars.
- The new check agrees with the risk code on all 78 journaled cases: it flags all 41 one-contract
  refusals and none of the 37 trades that opened.

## Decision

`risk.contract_fits` answers whether the largest position the settings allow (the per-position cap
at `max_leverage`) carries one contract. If not, and the coin has no open position, the AI is not
asked about it. One cent of slack covers rounding when another coin closes first. A coin with a position is always asked about as before.

## Consequences

- No trade changes because of the check itself: the rule still tries the entry and the refusal is
  still journaled. No stop, size, leverage, ladder or loss limit changes and no run is reset.
- Fewer AI calls and fewer grades on the $500 twins. The TA analyst (shadow) still reads every bar.
- Nothing the AI could act on is lost while `act_from_r` is not below `ask_from_r` (both are 1): a
  position it may act on triggers the question by itself.
- An entry refused for another reason (free cash, total size) is still asked about.
- The accounts still cannot trade ETH at this equity. Changing that is an owner decision.
- Undo: revert this commit.
