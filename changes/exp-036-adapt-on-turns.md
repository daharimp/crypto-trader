### Added
- `research/run_exp036.py` and `research/EXP-2026-036-results.{txt,jsonl}` (EXP-2026-036): after
  the Dec 17 squeeze caught every perps bot short, replays fast "the market turned" exits and
  flips (1-day to 8-day breakouts, 5/20 and 20/80 average crosses, 10/30 cross, squeeze-off-a-low;
  all on 4h closes, degen included, because its trend view is 4h)
  on BTC, ETH and SOL with the main (4h) and degen (1h) configs, 2020-10..2026-11. 49 of 52
  variants did worse than the plain trend rule; the slow 30-day flip already live on main (both windows)
  and a 20/80 exit on degen in 2024-26 (one window) helped. Research only; nothing in the bots changes.
