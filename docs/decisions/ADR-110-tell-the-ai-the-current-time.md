# ADR-110: Tell the AI the current time

- Status: accepted (paper only)
- Date: 2026-12-31
- Source: daily review of 2026-12-30.

## Context

The AI may skip an entry when a high-impact event is due within a few hours (ADR-082). Its facts
carry an event calendar from a report that is often an hour old, but no field said what time it is now. The intel reader also
keeps an event for two hours after it passes, with nothing to mark it as past.

The Fed minutes came out at 19:00 UTC on 2026-12-30. Between 20:02 and 20:06 UTC, six answers on
four accounts (main, spot-perps, main-500, main-hybrid) treated them as ahead or still pending. One said "about 25
minutes away", which was right for the 18:36 report it had read. On main-hybrid, three proposed
shorts were skipped for it. Of the 15 skips the AI has named `event`, those three came after the
event.

It also misjudged the wait before real events: at 05:04 UTC on 2026-12-23 it put a 13:30 release
"about 10 hours away".

## Decision

1. Every request to the decider, the challenger, the orchestrator and the macro analyst carries `now_utc`.
2. The prompts say to count the time to an event from `now_utc`, and that a scheduled event before
   it has already happened. The challenger rates a skip for a past event 3 (decisive).

3. Code does not mark events as past: unscheduled and date-only calendar entries carry a
   placeholder time, so a mark by time would be wrong for them.

## Consequences

- The AI's calls can differ, mostly entry skips. No stop, size, leverage or ladder value changes, and
  what the AI may do is unchanged.
- The calendar stays as old as the report; only the reading of it is fixed. The AI can still get a
  time wrong, so the daily review keeps checking `event` skips against the calendar.
- `ai_version` changes, so results split at this release.
- Not measured: whether event skips help. The three wrong ones happened to avoid a price jump.
