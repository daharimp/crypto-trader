# Trial ledger

Every test of a trading idea, passed or not (ADR-107). The more ideas are tried on one stretch of
prices, the more of them pass by luck, so the count matters as much as the verdict.

## Rules

1. Every new test adds a line here in the same pull request, also when it fails. The pass rule is
   written down before the run.
2. **2024-2026 is a reused window.** At least 38 studies read it before 2026-12-29. Call a result on
   it a second look, never a clean or out-of-sample test. 2020-2023 is where settings were chosen.
3. **Prices from 2027-01-01 on are sealed.** They are opened once per candidate, with its settings
   and pass rule already fixed: `research/replay_bot.py <bot> --change ... --forward`. Wait until
   there is enough data to answer the question, because a candidate gets one look. A candidate that
   was changed after its look is a new one, and the weeks it learned from no longer count for it.
4. Watching the running paper bots is not a test. The weekly audit (ADR-074) does read recent
   weeks, so a setting it proposes has already seen them.

## Tests

Prices to 2026-11 unless stated. Details: `research/EXP-2026-<n>-*`; 034 and later parts also in
`research/exp034-*` and `research/exp035-*`. Tests 001 to 010 are older spot work
(`docs/experiments/`). Eight replays without a number also read 2024-2026: `research/*-replay-results.txt`.

| EXP-2026- | Idea | Window used | Verdict |
|---|---|---|---|
| 011 | ten squeeze/Donchian add-ons on spot and perps | folds to 2026 | small differences; squeeze + volume + trend + vol target did best |
| 012 | retail-bot simulators (ADR-028) | - | mentioned in code only; no result file |
| 013 | 1/3/12-month momentum, long and short | 2017-2026 | not shown: shorts add nothing on 0 of 3 coins |
| 014 | 013 with measured funding | 2019-2026 | no rule passes |
| 015 | opening-leverage policies | 2019-2026 | volatility leverage: no better per dollar than 12x, far fewer liquidations; used |
| 016 | average + momentum consensus signal | 2019-2026 | contradicted |
| 017 | trend / mean-reversion switch | 2019-2026 | contradicted |
| 018 | spot entry rules | 2023-12..2026-11 | 50/200 best; mean reversion loses |
| 019 | long/short trend | 2023-12..2026-11 | both ways a little better than long only |
| 020 | direction layer | 2020-2026 | 50/200 both ways adopted |
| 021 | 38 average pairs, trend/range switch | 2020-2026 | slow 150-200 plateau; 10/30 range switch adopted |
| 022 | stops and take-profit ladders | 2020-2026 | fixed stop fine; ladders cost return |
| 023 | diagnosis, sizing, churn, costs | 2020-2026 | no variant beats live beyond noise |
| 024 | wide stop, top 20, fresh data | 2018-2026 | wide stop does not hold on fresh data: it is a smaller bet |
| 025 | cooldown, stop guard, correlation size, time limit | 2018-2026 | cooldown helps; the others do not |
| 026 | size by setup score | 2018-2026 | composite score passes by the smallest margin; adopted |
| 027 | Freqtrade cross-check of the engine | 2020-2026 | engines agree; not a strategy test |
| 028 | cooldown with size range | 2018-2026 | both pass (ten-coin account, since retired) |
| 029 | ladder 2/4/6R against 4/8/12R | 2020-2026 | worse in most cells; adopted by the owner |
| 030 | AI calls below 1R | Dec 2026 logs | worse than the rules; AI limited to 1R+, later reversed by the owner |
| 031 | small reversal flip | 2020-2026 | fast flips fail; 30-day flip adopted |
| 032 | episodes of AI entry skips | - | mentioned in code only; no result file |
| 033 | chart take-profits, early locks | 2020-2026 | mixed; chart TP1 cut main's hold return; both adopted by the owner |
| 034 | growing a $1,000 account | 2020-2026 | bigger bets worse; fewer coins and half size better |
| 034b | why 50x fails, three coins | 2020-2026 | 50x fails; three coins adopted |
| 035 | AI entry veto and caps (logs); 20-50x scalp | Dec 2026 logs; 2022-2026 | veto: small sample; scalp loses everything |
| 036 | fast turn exits and flips | 2020-2026 | nearly all worse; none adopted |
| 037 | setup-based turn exit | 2020-2026 | worse in most cells; off |
| 038 | AI entry answers that were lost | Dec 2026 logs | counting study, no price edge claimed |
| 039 | fewer flips, setup-score floor | 2020-2026 | closed 4h trend adopted on degen; the rest not |
| 040 | follow lane by pool size | Dec 2026 logs | $16,000 floor adopted; range still includes zero |
| 041 | AI asked about trades too small to open | Dec 2026 logs | counting study |
| 042 | winners not watched after an AI stop move | Dec 2026 logs | counting study |
| 043 | AI leaning on a ladder that is not there | Dec 2026 logs | counting study |
| 044 | does the AI know which averages chose the side | Dec 2026 logs | counting study |
| 045 | twelve chop and volatility responses | 2020-2026 | none passes |
| 046 | checking for trades more often than every 4h | 2020-2026 | none passes |
| 047 | 1h and 4h candles together | 2020-2026 | none passes |
| 048 | closing or banking when two or three warning flags are up | 2020-2026 | none passes; closing is much worse, banking half while ahead trades return for a smaller drawdown |
| - | low-leverage blended-speed trend book (gap review, 2026-12-29) | 2020-2026 | fails: Sharpe below main and below its own control |
| - | smaller size after account drawdowns (gap review, 2026-12-29) | 2020-2026 | fails: a smaller constant size does better |
| - | trying out the replay command (2026-12-29): main stop 25%; degen buffer 4; degen half size; all against the 8-16% size of that day | 2020-2026 | all fail the default rule; nothing proposed (half size went live by the owner's choice, ADR-102) |

## Sealed window openings

Written by `research/replay_bot.py --forward` before it runs; add the result by hand.

| Date | Bot | Candidate | Settings | Data to | Result |
|---|---|---|---|---|---|
