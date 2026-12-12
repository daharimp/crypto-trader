# ADR-063: Retire the top10 paper bot; `perps paper close-all`

- **Status:** Accepted (2026-12-11, owner, paper only)
- **Context:** The owner: "You can get rid of top 10 paper, I think it's better to focus on
  5" (the five-coin main, degen and spot-perps bots, ADR-062), then "just close the open
  trades". The bot had ten open positions. No command closed a paper account's positions by
  hand; runs could only be archived.

## Decision

- New `trader perps paper close-all --account <name> --reason ...`: with the service stopped,
  it closes every open position at the last saved bar's close (`meta.marks`), with the usual
  close fee and accrued borrow, and journals each as a `CLOSED` event whose reason is
  `OWNER_CLOSED: <reason>`. A coin without a saved price stops the whole command and nothing
  is closed (fail closed; no price is invented). Paper only: it writes the state file and the
  event log, nothing else.
- top10 leaves `docker-compose.yml`, the auto-deploy service list, the health check and the
  review accounts. Its AI budget (200 a day) goes to main 140, degen 280, spot-perps 140.
- The `top10` account name, `configs/perps/top10.yaml` and its code stay, so its archived runs
  can still be listed and read (`perps paper runs --account top10`).

## Consequences

- After this deploys, the old container keeps running until the owner removes it; the
  runbook (2f) has the three server lines: remove the container, `close-all`, `reset`.
- The closing price can be up to one hour old (the last hourly bar), which is fine for a
  paper account being retired.

## Follow-up (2026-12-11)

The retiring commit never deployed: `autodeploy.sh` sourced `PAPER_SERVICES` before pulling, so
it started the old list, Compose refused the removed `perps-top10`, and the deploy rolled back
and marked the commit failed. Auto-deploy now re-reads the list after the pull and after a
rollback (`reload_services`).
