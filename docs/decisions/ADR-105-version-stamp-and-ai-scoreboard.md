# ADR-105: Version labels on trades, and a scoreboard of AI against rules

- Status: accepted (report only, paper only)
- Date: 2026-12-29
- Asked by: owner, card "Approve the cleanup", 2026-12-29 01:38 UTC (no trade changes).

## Context

The gap review of 2026-12-29 found two measuring gaps. Nine changes to what the AI is asked or
allowed since 2026-12-17 left no mark in the event logs, so results cannot be split by version.
And gaps "since the start" include losses from before the rules-only copies began and periods
under another AI mode.

## Decision

**Labels.** `AI_DECISION`, `OPENED`, `CLOSED` and `LIQUIDATED` events of a running perps account
carry:

- `code_version`: the last commit that changed `src`, `pyproject.toml`, `uv.lock` or the
  `Dockerfile`, passed by `autodeploy.sh` as the build argument `TRADER_COMMIT`; `unknown` when
  the build had none. Not HEAD: a docs-only deploy then still builds the same image, restarts no
  bot and does not split the results.
- `ai_version`: a hash of every prompt, the answer format and `ai_trade_decisions`; `none` on
  rules alone. The account's AI mode is not in it, because mode changes are their own events.

They are added when events are written. The saved state is unchanged, and old events stay valid.

**Scoreboard.** `trader audit scoreboard` reads the event and equity logs and writes
`reports/audit/scoreboard.{json,md}`. For each account in `ai_authority.SHADOWS`:

- *Window*: from the later of the AI baseline and the latest mode change (`AI_AUTHORITY_REVOKED`,
  `AI_MODE_CHANGED`, or `SETTINGS_CHANGED` naming `ai_decisions`, `ai_authority` or `ai_mode`),
  over bars both accounts logged. The gap since the first baseline is shown too.
- *Trades in R* (net P&L over the opening stop's risk): matched trades (same coin and side opened
  within 24 hours, closest first), the copy's trades the AI skipped, its other missed trades, and
  AI-only trades. Open trades wait.
- *Actions*: what the trade each applied call touched made against the copy's. A skip is worth
  minus the copy's trade, or the difference when the AI only entered later. Calls that cannot be
  measured are counted with the reason.

One **market event** is a coin, side and UTC day; twin accounts are averaged into one.

**"Readable yet?"** (fixed here, before use) is yes with at least 20 market events on at least 10
UTC days, and 2.8 standard errors at or under 0.2R: enough to notice an average effect of 0.2R
80% of the time in a two-sided 5% test. The standard error is the larger of the plain one and the
one clustered by day, because coins move together. The rule ignores the size and sign of the
effect, so checking daily cannot turn a lucky run into a "yes".

**Running it.** `weekly_audit.sh`, already started by the watchdog in the background under its
own lock, runs it once a UTC day. A failure alerts once a day and stops neither the weekly audit,
the watchdog, the status push nor a bot.

## Check against the review (ops logs to 2026-12-29 01:20 UTC)

- Gaps since the baseline match the review on all six trading accounts: main -1.35, degen -2.22,
  spot-perps -1.41, main-500 -1.94, degen-500 +11.52, spot-perps-500 +0.10 points.
- Matched trades over the whole run: 13, 20 and 18 pairs (main, degen, spot-perps), as reviewed.
- Per-action values differ because the method does. The review replayed single calls against
  journal prices and valued open trades; this compares finished paper trades, so stops, fees and
  later effects count, but fewer calls can be measured yet: skip -0.10R over 18 events (review
  -0.04R over 26), take profit +0.52R over 3 (+0.19R over 9), tighten stop +0.60R over 2 (+0.23R
  over 13).
- Nothing is readable yet.

## Limits

- Labels read `unknown` until the second deploy: the first one still runs the old deploy script.
- main-hybrid's trades wait for the owner, so it is shown but never readable or pooled.
- Two kinds of call on one trade share its effect; the action rows do not add up.
- After the accounts drift apart, some unmatched trades come from different open positions, not
  from an AI call. They are shown as "another reason".
- The pooled and per-action rows cover every AI mode since each baseline.
- Nothing here changes a stop, size, leverage, ladder or AI mode, and no run is reset.
