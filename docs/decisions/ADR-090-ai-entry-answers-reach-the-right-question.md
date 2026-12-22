# ADR-090: The AI's flip-bar answers and re-entries follow their own rules

- Status: accepted (paper only)
- Date: 2026-12-22
- Source: daily scheduled review of 2026-12-21; both faults are departures from ADR-059.

## Context

1. **Re-entry after a loss.** ADR-059 lets the AI re-enter a coin the same UTC day only "after
   a winning exit". The account remembered that a coin had won at any time that day, and a later
   loss did not clear it. On Dec 20 degen's ETH short won at 13:03, the ETH long after it was
   stopped at 15:00, and the AI was still offered, and took, a "re-entry" at 20:02, citing "the
   last ETH trade was a winner". degen-500 did the same at 18:04. Both were stopped out.
2. **Lost answers on a flip.** When the rule turns a held coin round, the AI is asked about the
   position and about the new entry. Code kept one question per coin: the first answer (about the
   closing position) was read as the entry's, and the real entry answer was dropped as "repeated
   coin". A skip never counted on a flip, although the session already handles one ("the AI
   skipped this entry; a flip still closes"), and the hold on the old position was graded as a
   hold of the new trade.

## Evidence (EXP-2026-038, `research/run_exp038.py`, `research/EXP-2026-038-results.txt`)

Replay of the perps bots' event lines (rules-only copies left out) in the ops repo's history
through the production pairing and skip checks. The two re-entries are the only ones ever
applied: both followed a loss and lost $182.76 and $23.17. Of 22 flip bars with a dropped
answer, seven had a dropped skip; two of those would now count (spot-perps ETH long, which lost
$33.72, and main ETH short, still open) and five would still be refused by ADR-082. This is a
handful of trades: it shows the faults, not the size of any future gain.

## Decision

1. A coin counts as won today only while its **last** trade that day closed with a net gain; a
   losing close or a liquidation clears it.
2. `ai_pairing.pair` gives each answer the question its action fits. `hold` fits both, so it
   follows the order asked, and a lone `hold` is about the entry. Answers about the closing
   position are journaled as refused, so they change nothing and are never graded.
3. With full authority, an `open` for the side already held on a flip bar (allowed by ADR-087 on
   a confirmed setup) is no longer dropped either: it keeps the position. A position kept that
   way is asked about as a position only, so the AI may close it or tighten its stop.
4. The prompt says that a coin listed twice is flipping and wants both answers.

## Consequences

- No stop, size, leverage, ladder or loss-limit value changes, and no run is reset.
- Fewer same-day re-entries. A skipped flip entry still closes the old position and is asked
  again on the next bar.
- Watch: grades of flip-bar skips. The AI's applied skips stand at 110 right / 127 wrong on all
  accounts to date, so a skip that now counts is not certain to help.
- Undo: revert this ADR's commit.
