"""EXP-2026-047: do the 1-hour and 4-hour candles together (confluence) beat the 4-hour rule?

Owner, 2026-12-29 02:06 UTC: "can we look at both 1 and 4 hr candles then confluence".

All cells run on 1h candles, so stops are checked hourly in every cell. The 4h side is the live
rule on completed 4h candles. The 1h reading, from completed 1h candles, is one of:
``T`` the same rule on 1h candles; ``M`` the 10-bar over the 30-bar 1h average; ``S`` the
``setup_check`` of ADR-087 (volume, RSI, momentum).

* ``C4`` (control): follow the 4h side at each 4h close, as today.
* ``BOTH-T``/``BOTH-M``: hold a trade only while 1h and 4h agree; flat otherwise.
* ``IN-T``/``IN-M``/``IN-S``: open only at an hourly close where the 1h reading agrees with the 4h
  side; once open, hold until the 4h side turns, a stop or the ladder, as today.
* ``DIP``: open only when the 1h RSI(14) comes back through 50 toward the 4h side (a finished
  pullback); hold as ``IN``.
* ``SIZE-T``/``SIZE-M``: every 4h trade opens; largest size when the 1h agrees, smallest when not.
* ``LEAD-M``: between 4h closes the side may turn early when the 4h rule re-read with the latest
  price has turned and both 1h readings ``T`` and ``M`` agree with the new side.
* ``AGAIN-M``: ``IN-M``, and a coin stopped today may re-enter at a later hour when the 1h ``M``
  crosses to the 4h side again.

FOUR CLOCKS: EXP-2026-046 showed the 00/04/08 clock is a lucky one, so every cell and the control
run with 4h closes at +0, +1, +2 and +3 hours and are compared on the same clock.

PASS RULE (written before any run; per account, against ``C4``):
1. mean Sharpe over the four clocks higher in dev and in hold, and higher on at least 3 of 4 each;
2. mean max drawdown at most 2 points deeper in dev and in hold;
3. mean end of ``recent`` (Nov 24 - Dec 27 2026) not lower;
4. paired 20-day block bootstrap of the clock-averaged daily returns: the Sharpe gain summed over
   dev and hold is above zero in at least 95% of 2,000 resamples.
Ten cells on three related accounts: about one pass of step 4 is expected by luck. "hold" was used
by 20+ experiments, so it is a second check, not a clean test.

Loop, sizing, fills and what is not modelled (AI step, chart TP1, slow flip, funding, slippage) are
those of EXP-2026-046.

Usage: python research/run_exp047.py run <data_dir> <out_dir> <account> <window> <clock_h> [cells]
       python research/run_exp047.py table <out_dir>
"""

from __future__ import annotations

import json
import sys
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import exp023_lib as base
import exp024_lib as lib
import numpy as np
import run_exp039 as x39
import run_exp046 as x46

from trader.perps.math import PerpSide
from trader.perps.params import load_perps_params

COINS = x46.COINS
CELLS = (
    "C4 BOTH-T BOTH-M IN-T IN-M IN-S DIP SIZE-T SIZE-M LEAD-M AGAIN-M".split()  # noqa: SIM905
)
CLOCKS = (0, 1, 2, 3)


def rsi(c: np.ndarray, n: int = 14) -> np.ndarray:
    """RSI from plain sums, as ``ai_authority`` computes it; 50 while warming up."""
    d = np.concatenate([[0.0], np.diff(c)])
    up, dn = np.cumsum(np.maximum(d, 0)), np.cumsum(np.maximum(-d, 0))
    g, lo = up[n:] - up[:-n], dn[n:] - dn[:-n]
    return np.concatenate([np.full(n, 50.0), 100 * g / np.maximum(g + lo, 1e-12)])


class Hours:
    """One coin's 4h side and 1h readings at every hourly close, for one clock."""

    def __init__(self, data: Path, coin: str, clock: int) -> None:
        """Read the 1h candles and build the 4h closes that end ``clock`` hours past 00/04/..."""
        self.at, px, vol = x46.arrays(data, coin, "1h")
        self.boundary = (self.at - clock * 3600) % 14400 == 0
        t4, c4 = self.at[self.boundary], px[self.boundary]
        i4 = np.searchsorted(t4, self.at, side="right") - 1
        self.side4 = x46.sides(c4, i4, None)
        self.reread = np.where(self.boundary, self.side4, x46.sides(c4, i4, px))
        self.t = x46.sides(px, np.arange(len(px)), None)
        total = np.concatenate([[0.0], np.cumsum(px)])
        i = np.maximum(np.arange(len(px)), 29)
        fast = (total[i + 1] - total[i - 9]) / 10
        self.m = np.sign(fast - (total[i + 1] - total[i - 29]) / 30).astype(int)
        long, short = x46.setups(px, vol)
        self.s = np.where(long, 1, np.where(short, -1, 0))
        r = rsi(px)
        prev = np.concatenate([[50.0], r[:-1]])
        self.dip = np.where((prev < 50) & (r >= 50), 1, np.where((prev > 50) & (r <= 50), -1, 0))
        before = np.concatenate([[0], self.m[:-1]])
        self.cross = np.where(self.m != before, self.m, 0)

    def side(self, cell: str) -> np.ndarray:
        """The side the cell wants at each hourly close."""
        if cell.startswith("BOTH"):
            one = self.t if cell == "BOTH-T" else self.m
            return np.where(one == self.side4, self.side4, 0)
        if cell == "LEAD-M":
            turn = (self.t == self.reread) & (self.m == self.reread)
            look = self.boundary | turn
            last = np.maximum.accumulate(np.where(look, np.arange(len(look)), 0))
            return self.reread[last]
        return self.side4

    def reading(self, cell: str) -> np.ndarray | None:
        """The 1h reading that gates (or sizes) a new trade, or None."""
        kind, _, name = cell.partition("-")
        if kind == "DIP":
            return self.dip
        if kind in ("IN", "SIZE", "AGAIN"):
            return {"T": self.t, "M": self.m, "S": self.s}[name]
        return None


class ConfluenceAccount(x46.TimedAccount):
    """The paper account with a 1h gate or size on new trades (research)."""

    cell = "C4"
    gate: dict[str, dict[datetime, int]] | None = None

    def score(self, market: str, side: PerpSide, now: datetime) -> float:
        """The live setup score, or all-or-nothing by the 1h reading under ``SIZE``."""
        if self.cell.startswith("SIZE") and self.gate is not None:
            return float(self.gate[market].get(now) == (1 if side == PerpSide.LONG else -1))
        return super().score(market, side, now)

    def apply_signal(self, market, target, marks, now, decided_at=None):  # type: ignore[no-untyped-def]
        """Close as today; open only when the 1h reading agrees."""
        if market in self.stopped_today:
            # Reason: remember the stop even while the gate says no; otherwise the hour the 1h
            # crosses back looks like the hour of the stop (found in review, after the first run).
            self.out_since.setdefault(market, now)
        held = self.positions.get(market)
        new = target is not None and (held is None or held.side != target)
        if new and self.gate is not None and not self.cell.startswith("SIZE"):
            want = 1 if target == PerpSide.LONG else -1
            if self.gate[market].get(now) != want:
                target = None
        super().apply_signal(market, target, marks, now, decided_at)


def run(data: Path, out: Path, account: str, window: str, clock: int, cells: list[str]) -> None:
    """Replay each cell on one clock; save its stats and daily equity."""
    params = load_perps_params(None, x39.ACCOUNTS[account][0])
    start, end = x46.WINDOWS[window]
    feed, step = x46.feed_for(data, "1h", start, end), base.STEP["1h"]
    cls = ConfluenceAccount
    cls.parts, cls.step, cls.floor = {m: x39.score_parts(data, m) for m in COINS}, step, 0.0
    lib.PaperPerpsAccount = cls  # type: ignore[misc]
    hours = {m: Hours(data, m, clock) for m in COINS}
    when = {m: [datetime.fromtimestamp(s, UTC) for s in hours[m].at] for m in COINS}

    def keyed(m: str, xs: np.ndarray) -> dict[datetime, int]:
        return dict(zip(when[m], xs.tolist(), strict=True))

    out.mkdir(parents=True, exist_ok=True)
    for cell in cells:
        cls.cell = cell
        cls.sig = {
            m: {t - step: x46.SIDE[s] for t, s in keyed(m, h.side(cell)).items()}
            for m, h in hours.items()
        }
        reads = {m: h.reading(cell) for m, h in hours.items()}
        cls.gate = {m: keyed(m, r) for m, r in reads.items() if r is not None} or None
        again = cell.startswith("AGAIN")
        cls.again = {m: keyed(m, h.cross) for m, h in hours.items()} if again else None
        res = lib.run(params, feed, start, end, signals=cls.sig)
        sizes = [float(Decimal(e["collateral_usd"])) for e in res.events if e["event"] == "OPENED"]
        row: dict[str, Any] = {"account": account, "window": window, "cell": cell, "clock": clock}
        row |= {"stats": res.stats, "opens": len(sizes)}
        row["daily"] = {str(d): v for d, v in sorted(res.daily_equity.items())}
        path = out / f"{account}-{window}-{cell}-{clock}.json"
        path.write_text(json.dumps(row), encoding="utf-8")
        print(account, window, cell, f"+{clock}h", base.cell(res.stats), flush=True)


def table(out: Path) -> None:
    """Print each cell's four-clock averages and the pass rule."""
    rows = {}
    for p in sorted(out.glob("*.json")):
        r = json.loads(p.read_text(encoding="utf-8"))
        eq = np.array([10000.0, *r["daily"].values()])
        r["rets"] = np.diff(eq) / eq[:-1]
        rows[r["account"], r["cell"], r["window"], r["clock"]] = r
    for account in x39.ACCOUNTS:
        for cell in CELLS:
            r = {w: [rows.get((account, cell, w, k)) for k in CLOCKS] for w in x46.WINDOWS}
            c = {w: [rows.get((account, "C4", w, k)) for k in CLOCKS] for w in x46.WINDOWS}
            if not all(all(v) for v in [*r.values(), *c.values()]):
                continue

            def avg(xs: list[Any], name: str) -> float:
                return float(np.mean([x["stats"][name] for x in xs]))

            text, two = f"{account:10} {cell:8}", ("dev", "hold")
            wins = {}
            for w in two:
                pairs = zip(r[w], c[w], strict=True)
                wins[w] = sum(a["stats"]["sharpe"] > b["stats"]["sharpe"] for a, b in pairs)
                text += (
                    f" | {w} {avg(r[w], 'cagr'):6.1f}% sh {avg(r[w], 'sharpe'):5.2f} "
                    f"dd {avg(r[w], 'dd'):3.0f}% tr/mo {avg(r[w], 'trades_mo'):4.1f} "
                    f"better {wins[w]}/4"
                )
            text += f" | recent {avg(r['recent'], 'end'):6.0f}"
            if cell != "C4":
                mean = {
                    w: tuple(np.mean([x["rets"] for x in q[w]], axis=0) for q in (c, r))
                    for w in two
                }
                p = x46.gain([mean[w] for w in two])
                ok = [
                    all(avg(r[w], "sharpe") > avg(c[w], "sharpe") and wins[w] >= 3 for w in two),
                    all(avg(r[w], "dd") <= avg(c[w], "dd") + 2 for w in two),
                    avg(r["recent"], "end") >= avg(c["recent"], "end"),
                    p >= 0.95,
                ]
                text += f" | p {p:.2f} {''.join('Y' if x else 'n' for x in ok)}"
                text += " PASS" if all(ok) else ""
            print(text)


if __name__ == "__main__":
    if sys.argv[1] == "table":
        table(Path(sys.argv[2]))
    else:
        d, o, acc, win, k = sys.argv[2:7]
        names = sys.argv[7].split(",") if len(sys.argv) > 7 else CELLS
        run(Path(d), Path(o), acc, win, int(k), list(names))
