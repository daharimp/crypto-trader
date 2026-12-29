# CLAUDE.md

### Project awareness
- Read `PLANNING.md` and `TASK.md` first; the controlling spec is `docs/spec/` (start with
  `code-session-handoff.md` and `execution-plan.md`).
- Add new tasks as a dated file in `tasks/` (one file per piece of work, see
  `tasks/README.md`); mark them done when finished; record discoveries under "Discovered
  During Work" in `TASK.md`. Describe each change in its own file in `changes/` (see
  `changes/README.md`); do not edit `CHANGELOG.md` or add sections to `TASK.md` in a pull
  request, because shared lines make open pull requests conflict.

### Non-negotiable safety rules (docs/spec/code-session-handoff.md §0.1, amended by ADR-023 and ADR-025)
- Paper/simulated by default. Real-money **spot** orders exist only in the gated `live`
  environment through `trader/execution/adapters/kraken_live.py` (ADR-023 lists the gates).
  Never weaken or bypass a live gate, the capital cap, or the adapter parameter allowlist.
- Never add withdrawals or transfers, in any form. Leverage, shorting, and perpetuals exist
  only in the paper-only `trader/perps/` package (ADR-025): no wallet keys, no signing, no
  transactions, and every perps risk value stays `TBD` until the owner approves it (UD-23).
  Spot code stays long-only with no leverage or margin. API keys are read only from environment variables on the server, never stored in
  the repository, configs, logs, or chat.
- Deterministic risk code has final authority; strategies never size orders.
- Never replace `TBD` values or invent risk defaults. Missing values must fail closed (exit 3).
- If blocked, log it in `BLOCKERS.md`, stay fail-closed, never weaken a test or check.
- `trader.domain` may import only the stdlib and Pydantic.
- No guaranteed-profit language anywhere.

### Tooling
- Use `uv`: `uv sync`, `uv run pytest`, `uv run ruff check .`, `uv run ruff format .`,
  `uv run mypy src`.
- Python 3.11+, Pydantic v2, type hints, Google-style docstrings, files under 500 lines,
  `# Reason:` comments for non-obvious logic.
- Tests live in `tests/` (unit, integration, e2e, safety): at least an expected case, an edge
  case, and a failure case for new features.
- Record your own implementation decisions as ADRs (`docs/decisions/ADR-0NN-*.md`).

### Pull requests and commits (owner rule, 2026-12-17)
Every pull request, from any person or agent, follows `.github/PULL_REQUEST_TEMPLATE.md` and
`CONTRIBUTING.md`. The owner shows these PRs to others, so keep them short and exact:
- Title: under ~70 characters, says the outcome, names ADR/EXP/UD IDs, and ends in
  "(research only)" or "(docs only)" when true.
- **What and why**: the owner's reason first (quote or UD card, with the UTC time), then one
  bullet per real change. Then **Risk / paper status**: whether any stop, size, leverage,
  ladder or other risk value changed, whether a run is reset, and that it is paper only.
- **How it was tested**: the commands run and their results (pytest, ruff, mypy, CI on the
  head commit), and the new test files. Never claim a check that was not run.
- **Safety checklist**: every item checked and true; where an item does not apply, say why
  on that line instead of ticking it silently.
- No padding: no repeated summaries, no internal process notes, no profit promises. Edit the
  description when the diff changes so it stays accurate.
- Commit messages: imperative subject under ~72 characters, blank line, what and why, with
  decision IDs.

### Daily review: grade the AI (ADR-059, ADR-060)
The daily scheduled review also checks the AI step on every perps bot, from the event logs
(`logs/perps-*-events.jsonl` in the ops repo) since the last review, and on Moonbot
(`logs/moonbot-events.jsonl`, ADR-078: `move_after_pct` over `grade_min` minutes; the $500 twin
is retired, ADR-103):
- Hit rate per action (`take_profit`, `close`, `tighten_stop`, `skip`, `enter`, `hold`) and
  per bot, from `AI_DECISION_GRADED` (`verdict` right / wrong / neutral, `move_after`).
- How often it was asked and how often it was refused, skipped or failed: `AI_DECISION` with
  `refused`, and `AI_DECISION_SKIPPED` (reason: budget, provider error, empty answer). Name
  the failing model.
- Use the scoreboard (`reports/audit/scoreboard.md`, ADR-105) for AI against rules, never raw
  since-start gaps, and call a result only where it says "readable yet? yes".
- Closed-trade results (count, win rate, net P&L, average R) before and after each bot's
  `SETTINGS_CHANGED` line that turned the AI on, never split by deploy time.
- Proposals: changes to the AI prompt, `ask_from_r`, `follow_bars`, `daily_call_budget` or the
  model list (`configs/assistant.yaml`) are paper-only tuning and may auto-merge on green CI in the Monday release.
  Any change to a stop, take-profit, size, leverage or other perps risk value waits for the
  owner.
- Wallet-follow freeze (UD-50, ADR-103): until the pass-or-stop review on 2027-02-28, do not
  change or propose changes to wallet-follow's rules, except bug and safety fixes. The review
  passes only if the mean return per trade since 2026-12-29 is above zero with a 95% range that
  excludes zero; otherwise the lane is archived and stopped, with the owner's OK. The meme lanes
  are research, not a path to live.
- Weekly release (ADR-107): AI and strategy changes to running perps bots merge together on Mondays (UTC), not when ready; bug, safety and owner-requested changes any time. See `CONTRIBUTING.md`.
