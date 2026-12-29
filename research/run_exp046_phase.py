"""EXP-2026-046 follow-up, added after its results: is 00/04/08 UTC special, and does staggering help?

The independent review found that moving the 4h clock changes the control as much as many cells do.
``run`` replays cells with the 4h closes moved by k x 15 minutes (setup scores and daily moves stay
on the standard clock). ``stagger`` combines four ``C4`` accounts whose clocks are 0/1/2/3 hours
apart, a quarter of the money each, so that one of them decides every hour. This look came after
the results, so it is weaker evidence than the pre-registered cells.

Usage: python research/run_exp046_phase.py run <data_dir> <out_dir> <account> <window> <cells> <k,k>
       python research/run_exp046_phase.py stagger <out_dir>
"""

from __future__ import annotations

import json
import sys
from datetime import UTC, datetime
from pathlib import Path

import exp023_lib as base
import exp024_lib as lib
import numpy as np
import run_exp039 as x39
import run_exp046 as x46

from trader.perps.params import load_perps_params

COINS = x46.COINS


def move_clock(v: x46.View, k: int) -> None:
    """Rebuild a coin's 4h closes from its 15m closes, ``k`` x 15 minutes later."""
    v.boundary = (v.at - k * 900) % 14400 == 0
    v.t4, v.c4 = v.at[v.boundary], v.px[v.boundary]
    v.i4 = np.searchsorted(v.t4, v.at, side="right") - 1
    v.closed = x46.sides(v.c4, v.i4, None)
    v.reread = np.where(v.boundary, v.closed, x46.sides(v.c4, v.i4, v.px))


def run(data: Path, out: Path, account: str, window: str, cells: list[str], ks: list[int]) -> None:
    """Replay cells at each clock shift."""
    params = load_perps_params(None, x39.ACCOUNTS[account][0])
    start, end = x46.WINDOWS[window]
    feed, step = x46.feed_for(data, "15m", start, end), base.STEP["15m"]
    cls = x46.TimedAccount
    cls.parts, cls.step, cls.floor = {m: x39.score_parts(data, m) for m in COINS}, step, 0.0
    lib.PaperPerpsAccount = cls  # type: ignore[misc]
    views = {m: x46.View(data, m, "15m") for m in COINS}
    when = {m: [datetime.fromtimestamp(s, UTC) for s in views[m].at] for m in COINS}
    out.mkdir(parents=True, exist_ok=True)
    for k in ks:
        for v in views.values():
            move_clock(v, k)
        for cell in cells:
            cls.sig = {
                m: {
                    t - step: x46.SIDE[int(s)]
                    for t, s in zip(when[m], views[m].side(cell), strict=True)
                }
                for m in COINS
            }
            cls.again = None
            if "R" in cell:
                n = int(cell.lstrip("WR"))
                cls.again = {
                    m: dict(
                        zip(
                            when[m],
                            np.where(v.boundary, 2, 0) if n == 240 else v.setup(n),
                            strict=True,
                        )
                    )
                    for m, v in views.items()
                }
            res = lib.run(params, feed, start, end, signals=cls.sig)
            daily = {str(d): v for d, v in sorted(res.daily_equity.items())}
            path = out / f"{account}-{window}-{cell}-{k}.json"
            path.write_text(json.dumps({"stats": res.stats, "daily": daily}), encoding="utf-8")
            print(account, window, cell, f"+{k * 15}min", base.cell(res.stats), flush=True)


def _stats(equity: np.ndarray) -> str:
    r = np.diff(equity) / equity[:-1]
    year = (equity[-1] / equity[0]) ** (365.25 / len(r)) * 100 - 100
    drop = (1 - equity / np.maximum.accumulate(equity)).max() * 100
    return f"{year:5.0f}%/y Sharpe {r.mean() / r.std() * 365**0.5:.2f} daily-close drop {drop:.0f}%"


def stagger(out: Path) -> None:
    """Four quarter-size accounts, one deciding each hour, against each alone."""
    for account in x39.ACCOUNTS:
        for window in x46.WINDOWS:
            paths = [out / f"{account}-{window}-C4-{k}.json" for k in (0, 4, 8, 12)]
            if not all(p.exists() for p in paths):
                continue
            daily = [json.loads(p.read_text(encoding="utf-8"))["daily"] for p in paths]
            days = sorted(set.intersection(*(set(d) for d in daily)))
            eq = np.array([[10000.0] + [d[t] for t in days] for d in daily])
            corr = np.corrcoef(np.diff(eq) / eq[:, :-1])[np.triu_indices(4, 1)].mean()
            for h, row in enumerate(eq):
                print(f"{account} {window} clock +{h}h   {_stats(row)}")
            print(f"{account} {window} staggered   {_stats(eq.mean(0))} (correlation {corr:.2f})")


if __name__ == "__main__":
    if sys.argv[1] == "stagger":
        stagger(Path(sys.argv[2]))
    else:
        d, o, acc, win, names, shifts = sys.argv[2:8]
        run(Path(d), Path(o), acc, win, names.split(","), [int(s) for s in shifts.split(",")])
