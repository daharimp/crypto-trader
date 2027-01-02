# ADR-112: Percentages sent to Moonbot's AI carry their sign

- Status: accepted (paper only)
- Date: 2027-01-02
- Source: daily review of 2027-01-01.

## Context

Moonbot's AI gets the share of supply held by a coin's top 10 holders as a bare number in percent.
For most coins it is under 1, such as 0.74. The model read that as 74% in some answers and as 0.74%
in others, for the same coin.

Since the v5 run began (2026-12-29 02:38 UTC to 2027-01-02 00:17 UTC) the AI stated this share in
192 of its 267 answers. In 60 of them, on 12 coins, it gave more than 30%. Twenty of those were
entry questions, and a coin over 30% never reaches an entry question: the `max_top10_pct` filter
refuses it first. On seven coins the journal has both readings (0.74% and 74%, 0.56% and 56%).

It mattered once. On 2026-12-29 the AI skipped one coin twice, giving "57.5%" as its main reason.
The coin then rose 31% and 20% within the hour. Those were the only two skips that counted, and
their $518.70 cost passed the 5% limit of ADR-089, so the AI has been advice only since 04:41 UTC
that day.

## Decision

Every percentage in the facts sent to Moonbot's AI is text with its sign (`"0.74%"`): top-10 share,
5-minute and 1-hour change, open profit and the part of the position left.

## Consequences

- The AI's answers can differ. They stay advice only: nothing here gives it its authority back.
- Saved answers are replayed as they are, so a restart reaches the same state.
- The filter itself was right throughout. No filter, stop, size, ladder or time limit changes, and
  no run is reset.
- The track record the AI sees still holds grades of misread calls.
- Not measured: whether its calls improve. The model cannot be asked again about past facts from
  here, so the daily review checks the next answers for shares over 30%.
