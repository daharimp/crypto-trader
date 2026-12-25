# ADR-094: The wallet watch always prices the coins the follow lane holds

- Status: accepted (paper only)
- Date: 2026-12-25
- Source: daily scheduled review of 2026-12-24.

## Context

The follow lane (ADR-085) checks its exits when a price arrives. The wallet watch asks for prices of
coins it saw bought in the last hour, and kept that list only in memory. A deploy restarts the watch,
so it stopped pricing every coin bought before the restart, and an open position in one of them had
no working stop or time limit.

## Evidence (`follow-events.jsonl`, run since 2026-12-17)

The time limit is 30 minutes. In the journal (1,173 closes, some rewritten by earlier replays) three
positions outlived it by more than two minutes. Each was open when a pull request merged, which
deploys within minutes. The restart is inferred from that timing; the code explains it.

| Coin | Bought (UTC) | Merge | Result |
|---|---|---|---|
| DnULrLmZ | Dec 17 20:35 | PR 133, 20:41 | still open on Dec 25 |
| BKxkxeDg | Dec 17 23:04 | PR 137, 23:14 | still open on Dec 25 |
| 3d2zkSWQ | Dec 18 00:21 | PR 138, 00:43 | closed after 64 minutes |

The two still open cost $331, are valued at a week-old price in the lane's equity, and use two of its
five slots.

## Decision

Before each price round the watch reads the open positions from the lane's summary file
(`data/state/follow-summary.json`) and prices those coins first. A missing or unreadable file keeps
the last list. The cap on priced coins is unchanged.

## Consequences

- Exits keep running through a restart. No stop, size, slot, take-profit or time limit changes.
- After the deploy the two old positions close on the first price, if DexScreener still lists the
  coin. The usual guards apply: a price over 20 times the old one is held and the time limit closes
  at the old price; a pool without liquidity books a full loss. The lane's equity may drop by up to
  their current value.
- A coin with no listed pair still gets no price and stays open. How to book such a position is a
  separate decision.
