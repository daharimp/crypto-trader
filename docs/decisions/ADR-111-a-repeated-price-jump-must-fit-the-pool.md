# ADR-111: A repeated price jump must fit the pool before the follow lane trades it

- Status: accepted (paper only, bug fix)
- Date: 2027-01-01
- Source: daily review of 2026-12-31. Wallet-follow's rules are frozen until 2027-02-28 except for
  bug and safety fixes (UD-50, ADR-103); this is a bug fix.

## Context

The follow lane (ADR-085) ignores a price more than 20 times the last one until a second price
repeats it. Twice the same absurd quote came back 20 seconds later and the lane "sold" everything
at it:

| Coin | Last price | Quote | Booked |
|---|---|---|---|
| D8Mhy3sn, 2026-12-18 12:30 UTC | $0.0000152 | $276.15 | +$1,215.19 |
| 9EhZgQNJ, 2026-12-31 15:40 UTC | $0.0000199 | $904.34 | +$4,955.00 |

The second one made the account look about four times its real size, so later bets were about four
times too large. It also turns the average trade since 2026-12-29 from -14% to +72%, which is the
number the 2027-02-28 pass-or-stop review reads.

The journal has 20 such jumps on coins the lane held (2026-12-18 to 12-31). In 18 the quoted pool
was under 10% of the coin's peak, so the lane closed them as rugs at once. Only these two had a pool
just large enough to pass that test, and both repeated. So a repeated absurd quote probably means
that the coin's real pool is gone and another one is being quoted.

## Decision

1. A repeated jump is accepted only if the pool is large enough for it. In a constant-product pool
   a price N times higher means about sqrt(N) times more dollars in the pool. The lane asks for a
   quarter of that, to allow for liquidity added or removed between quotes. Every jump after the
   first is judged this way, also one that swings too much to count as a repeat.
2. A refused quote counts as no price. Nothing is sold on it, unless its pool is small enough for
   the rug exit. Thirty minutes without a usable price books a full loss, as the owner chose for
   coins that lost their price (ADR-098). If a normal price returns first, every exit works again.
3. The first refusal is journaled as `PRICE_HELD` with reason `pool_too_small` and both pool sizes.
4. A restart replays the run, so the check has a start time, `jump_pool_from`, saved once in the
   state file (as in ADR-093). The past, including the fake $4,955, replays as it happened.
5. The settings `version` stays 1, because a change would archive and restart the run.

## Consequences

- Both fake sales would have been refused. Their pools were about $2,800 and $10,200, worked back
  from what the sales booked; the prices needed pools thousands of times larger.
- A real jump of more than 20 times within 20 seconds on a pool that hardly grew is now ignored and
  can end as a full loss. None is in the journal for a coin the lane held; jumps on other coins are
  not fully recorded. A coin whose first quote is far too low may be missed as a buy.
- During a refusal the lane cannot sell, so a real loss may be booked up to 30 minutes late.
- The booked $4,955 and the larger bets stay until the owner decides otherwise. The 2027-02-28
  review must leave out 9EhZgQNJ.
- No stop, size, slot count, take-profit or time limit changes, and no run is reset.
- Undo: revert this commit. Jumps refused in the meantime could then replay as sales, so archive
  the run first.
