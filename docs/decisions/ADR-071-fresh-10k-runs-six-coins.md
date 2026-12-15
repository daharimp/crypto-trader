# ADR-071: Fresh $10,000 runs on six coins, sized by setup score; spot retired

- Status: accepted (paper only), owner decisions UD-40, UD-41, UD-42
- Date: 2026-12-15

## Context

The owner, 2026-12-15: "Get rid of TRX" (stopped out on every bot Dec 12-15), "I want 10,000
in each account", "get rid of spot" (the spot bot never traded), "also risks up to 50% of
the account per day with each account just more risk", "5 for all of them except memecoins
... BTC, ETH, SOL, XRP and 2 more wild cards", "not % per coin but % based on how good the
setup is". Cards: "Yes, fresh $10k runs, retire spot"; "50% day cap + bigger sizes"; coins
"BTC ETH SOL XRP ZEC HYPE" ("actually the 3rd option").

A market list or starting balance cannot change inside a run (`SessionStateError`), so each
account is closed, archived and restarted.

## Decision

On main (`jupiter.yaml` v14), degen (`jupiter-degen.yaml` v5) and spot-perps
(`jupiter-spot-perps.yaml` v4):

- `starting_collateral_usd` 10,000 (UD-40).
- Markets BTC, ETH, SOL, XRP, ZEC, HYPE (UD-42); TRX, BNB, DOGE, LINK out.
- Setup-score sizing (ADR-054) on: `min_collateral_per_position_pct` 8,
  `max_collateral_per_position_pct` 16 (UD-41). 6 x 16% = 96% of equity, so all six fit.
- `daily_loss_limit_pct` 50 (UD-41). `max_open_positions` 6.
- `max_total_size_pct_of_equity` 2400 on main and degen (6 x 16% x 25x, the leverage
  ceiling), so the size cap never blocks one of the six; spot-perps (1x) keeps 100.
  This number is worked out, not given by the owner: approved by merging this change.

Unchanged: stops (30% of collateral on main and degen, 6% on spot-perps), the 2R/4R/6R
ladder, the leverage rule, the 3.5% liquidation rule, the AI step.

Spot (`paper` service, `session run`) is retired: out of `docker-compose.yml`, the deploy
list and the health check. `perps` now carries the compose `build: .` line.

## What 50% means here

With six positions at most 16% each and a 30% stop, all six stopped on one day costs about
6 x 16% x 30% = 29% (main, degen); spot-perps at 1x with a 6% stop about 6%. The 50% cap is
a ceiling the stops reach first; it only binds on gaps past a stop.

## Server steps

RUNBOOK 2g: hold deploys, stop the bots, close-all + reset each perps account (archives the
run), archive the spot session files, remove the `paper` container, merge, release the hold.
