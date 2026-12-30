# ADR-109: Warning flags alone are not a reason to close

- Status: accepted (paper only); ships in the Monday release of 2027-01-04 (ADR-107)
- Date: 2026-12-30
- Source: daily review of 2026-12-29. Amends the prompt wording of ADR-089.

## Context

The owner asked for open trades to be re-checked against the market (2026-12-18 05:04 UTC: "maybe if
sell/buy volume goes up it may invalidate"). ADR-089 gave the AI flags for that and told it that
several flags "mean the trade is invalidated: close it".

On 2026-12-29, the first day of full authority on main and degen (UD-51), the AI closed four trades and
banked part of one four times. Seven of the eight calls named two flags. EXP-2026-048 replayed the
habit: all six closing versions trailed holding on Sharpe and drawdown in 2020-2023 and in
2024-2026, and flagged trades moved in favour over the next day about as much as the others. Banking
half while ahead gave a smaller drawdown for a lower return.

## Decision

The prompt now calls the flags warnings, gives the replay's result, and asks for a reason beyond
them before a close. In a trade that is ahead they may still support a bank or a tighter stop.

## Consequences

- The AI keeps every right it has, and the re-check still runs on every bar. Code does not refuse
  a close that names only flags.
- Fewer early closes are expected; that is not measured. The version stamp (ADR-105) separates
  the calls made before and after.
- No stop, size, leverage or ladder value changes, and no run is reset.
