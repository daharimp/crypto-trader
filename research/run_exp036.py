"""EXP-2026-036: adapt inside a trade when the market turns (owner, 2026-12-17).

Owner, after the Dec 17 squeeze (BTC +8%, ETH +12% off the Dec 16 18:00 UTC low) caught every
perps bot short: "we need to be adaptable ... the aim is fast flips ... all of the above".

Same loop as EXP-2026-031 (``run_exp031.run``: real ``PaperPerpsAccount``, live configs,
decide at the close, fill at the next open), on the three live coins (BTC, ETH, SOL) only.
A turn detector runs next to the trend rule on the account's own candles, from data up to
the decision bar only. While it points against the trend rule the bot either:

* ``flat``: closes the trend position and stays out (an adaptive exit / "cut on a turn");
* ``flip``: closes it and holds the turn side at ``rev_pct`` of equity, own stop and ladder.

Turn detectors (N in 4h bars: the feed's trend view is 4h closes plus the current bar's close,
on degen too, so D24 there is 4 days, not 24 hours):

* ``D<N>``: the close breaks the highest (lowest) close of the previous N bars against the
  trend; off when it crosses back through the previous N/2 extreme (EXP-2026-031's rule).
* ``M<f>x<s>``: the f-bar average crosses the s-bar average against the trend.
* ``R<N>``: the close is more than 2.5 average N-bar true moves (close-to-close) away from
  the lowest (highest) close of the previous N bars, against the trend (a squeeze off a low).

Usage: python research/run_exp036.py <data_dir> <cache_dir> <account> <window> <cell>[,...]
Cells: BASE, or <detector>-<mode>-<rev_pct>, e.g. D12-flip-12, M5x20-flat-0.
Past data, not a forecast.
"""

from __future__ import annotations

import json
import sys
from collections.abc import Callable
from decimal import Decimal
from pathlib import Path

import exp023_lib as base
import exp024_lib as lib
import run_exp031 as x31

from trader.perps.math import PerpSide
from trader.perps.params import load_perps_params

D = Decimal
COINS = ("BTC", "ETH", "SOL")
x31.COINS = COINS  # Reason: the 031 loop reads its module-level coin list.
WINDOWS = {**x31.WINDOWS, "all": (x31.WINDOWS["dev"][0], x31.WINDOWS["hold"][1])}


def factory(rule: str) -> Callable[[], Callable[[list[Decimal]], PerpSide | None]]:
    """Per-coin turn detector: the side against the trend while a turn is on, else None."""
    if rule.startswith("D") or rule == "X":
        return x31.reversal_factory(rule)

    def make() -> Callable[[list[Decimal]], PerpSide | None]:
        trend_fn = base.live_signal()

        def fn(closes: list[Decimal]) -> PerpSide | None:
            trend = trend_fn(closes)
            if trend is None:
                return None
            against = PerpSide.LONG if trend == PerpSide.SHORT else PerpSide.SHORT
            if rule.startswith("M"):
                f, s = (int(v) for v in rule[1:].split("x"))
                a, b = x31._sma(closes, f), x31._sma(closes, s)
                if a is None or b is None or a == b:
                    return None
                side = PerpSide.LONG if a > b else PerpSide.SHORT
                return side if side == against else None
            n = int(rule[1:])  # R<N>
            if len(closes) <= n + 1:
                return None
            window = closes[-n - 1 :]
            moves = [abs(window[i] - window[i - 1]) for i in range(1, len(window))]
            unit = sum(moves, D(0)) / len(moves)
            if unit == 0:
                return None
            last, prev = closes[-1], closes[-n - 1 : -1]
            if against == PerpSide.LONG and (last - min(prev)) / unit > D("2.5"):
                return PerpSide.LONG
            if against == PerpSide.SHORT and (max(prev) - last) / unit > D("2.5"):
                return PerpSide.SHORT
            return None

        return fn

    return make


def main(data: Path, cache: Path, account: str, window: str, cells: list[str]) -> None:
    file, tf, trend_pct = x31.ACCOUNTS[account]
    params = load_perps_params(None, file)
    feed = lib.build_feed(data, tf, list(COINS), cache)
    start, end = WINDOWS[window]
    for cell in cells:
        if cell == "BASE":
            res = x31.run(params, feed, start, end, None, "flip", trend_pct, D(0))
        else:
            rule, mode, rp = cell.split("-")
            rev = feed.signals(f"rev36-{rule}", factory(rule))
            res = x31.run(params, feed, start, end, rev, mode, trend_pct, D(rp))
        out = {"account": account, "window": window, "cell": cell}
        out.update({k: round(float(v), 2) for k, v in res.stats.items()})
        print(json.dumps(out), flush=True)


if __name__ == "__main__":
    main(Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3], sys.argv[4], sys.argv[5].split(","))
