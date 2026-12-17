### Added
- Full AI authority on paper perps main and degen (ADR-087, UD-47): with `ai_authority: full`
  the AI step is asked every bar and may cut a trade at any R, and `open` a coin either way
  only on a setup code confirms (volume, RSI, MACD momentum) and never on the bar it exited
  that coin (no quick flips); code still sizes every trade and gives it the account's stop
  and ladder. The
  chosen side holds until its trade ends or the trend rule agrees (`AI_STEER_ENDED`).
- Rules-only copies `main-rules` and `degen-rules` (services `perps-main-rules`,
  `perps-degen-rules`): the same config files with the AI step taken out at load.
- Authority is pulled back for the rest of the run once an account's return trails its copy's
  by 5 points (`AI_AUTHORITY_REVOKED`).

### Changed
- `configs/perps/jupiter.yaml` v18 and `jupiter-degen.yaml` v8: `ai_authority: full`. Sizes,
  stops, leverage and ladder unchanged; the runs continue.
