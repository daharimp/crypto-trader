# ADR-073: A weekly strategy audit that replays the week against alternatives

- Status: accepted (paper only)
- Date: 2026-12-15
- Asked by: owner ("Yes build all 6", item 5 of the coordinator's list: "replays the week
  against alternatives, like a different stop or coin list, and proposes one change with
  evidence"); owner: "Don't duplicate tasks I thought we had a grader?"

## Context

Trades are already graded three ways, and this ADR adds no new grader:

- every closed trade gets a free per-trade review from candles around it and the
  excursions while it was open (ADR-045, ADR-052, ADR-068);
- every AI call is graded right/wrong a day later and fed back to the AI (ADR-060, ADR-070);
- the daily Claude review reads both.

Two gaps were left. Rule exits (stop-outs, ladder steps, signal flips) were never checked
against what the price did after the exit (the per-trade window ends one bar after it, and
only AI calls are graded later). And nobody asked whether the settings themselves still fit:
the daily review judges one day, and replays were run by hand when a change was already on
the table.

## Decision

`trader audit weekly` (src/trader/perps/audit_replay.py, weekly_audit.py, audit_run.py):

1. Fetch the latest public Kraken candles (1h, 4h, 1d) of every running perps account's
   coins and merge them into `data/candles/kraken/<COIN>-<tf>.json`. Kraken keeps only 720
   candles a timeframe, so the store grows each week and later audits can look further back.
2. Per account, drive `PerpsSession` (the code the server runs) hour by hour over the stored
   candles with the AI step off, the feed answering as Kraken would have at that hour (719
   completed candles and the forming one at the hour's open), as `research/live_path_range.py`
   does.
   - **Rules only, this week**: the current settings from the start of the week (or of the
     run, if later). Actual return minus this is what the AI step and live timing changed.
   - **Alternatives** over up to 84 days (cut to the stored candles, after a warm-up): the
     current settings, stop at 0.75x and 1.25x, no take-profit ladder (when there is one),
     and each coin left out (with three or more). All start flat at the starting equity.
3. For every trade closed this week, follow the price 24 hours after the exit:
   `stopped_then_recovered` (a stop-out, then the price came back to the entry), `stop_held`,
   `left_on_table` (another 1R in the trade's favour came before 1R against), `good_exit`
   (1R against came first), `neutral`, or `not_yet`. 1R is the opening stop distance
   (ADR-068), else 1% of the entry.
4. Moonbot's week from its own journal: closed trades, win rate, net, exits, rugs and
   skipped entries by reason. Its coins have no Kraken candles, so it is not replayed.
5. Write `data/reports/audit/weekly-<day>.json` and `.md`; the hourly status push copies
   them to the ops repo (`reports/audit/`).

**The rule (pre-registered, `weekly_audit.pick`).** At most one alternative per account is
proposed, the one with the largest gain among those that: beat the current settings by at
least 2 points of return over the long window; are not worse over the last 7 days; are not
worse in either half of the long window; closed at least 10 trades; and have a worst
drawdown at most 2 points deeper. Otherwise the verdict is "keep the current settings".
About ten alternatives are tried per account each week, so one of them beating the current
settings by luck is likely; the margin and the halves test make a lucky pick less likely,
they do not rule it out.

**Every alternative changes a risk value (stop, ladder) or the coin list**, and a coin list
change starts a new run. So the audit only *proposes*; the weekly review passes the proposal
to the owner, and nothing is applied without the owner's yes (UD-23, CLAUDE.md).

**Running it.** `scripts/ops/weekly_audit.sh`, started in the background by every watchdog run
(no new cron line, so no server step): it runs when no report exists, on Mondays (UTC) once the
newest report is over 5 days old, or on any day once it is over 8 days old. It holds its own
lock, never the shared ops lock, so deploys and health checks are never kept waiting; it waits
while auto-deploy is on hold (a reset may be in progress), and alerts once a day if it fails.

**Reading it.** A weekly cloud scheduled task reads the report from the ops repo after the
Monday push, writes `reviews/weekly-<day>.md` there and brings any proposal to the owner.

## Consequences

- The replays are rules only: the AI step cannot be replayed honestly (EXP-2026-029), so its
  effect is measured only as "actual minus rules-only", which also contains fill timing and
  the live account's starting positions when the week did not start flat (the report says
  so).
- Stops fill at the stop price, fees and borrow are the config's; there is no funding. The
  candles are Kraken's, the same feed the bots read.
- An hourly account (degen) is first judged on about 29 days, since Kraken keeps 30 days of
  1h candles; the window grows by a week with every audit. A 4h account gets the full 84 days
  at once (720 4h candles = 120 days, less a 200-candle warm-up).
- The audit takes minutes of CPU once a week on the server, inside the `cli` container.
