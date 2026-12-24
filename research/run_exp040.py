"""EXP-2026-040: does the wallet-follow lane lose its money in the smallest pools?

Reads the lane's own journal (``follow-events.jsonl`` in the ops repo) and groups its closed
paper trades by the pool's liquidity at the buy. Only trades opened after ``FROM`` count: PR 139
(merged 2026-12-18 01:12 UTC) stopped most fake prices. A trade closed at over ``MAX_X`` times its
buy price is dropped and printed: a bad quote that repeats still passes that guard.

Prints, per minimum pool size: trades kept, mean return per trade with a bootstrap 95% range
(whole UTC hours resampled, because trades close together are not independent), the mean without
the five best trades, the rug share, and the mean per day. Then, for the chosen floor, a
permutation test (it treats trades as independent, so its p is too small), the dollars the lane
booked on each side, the result without the best day and the best wallet, and both halves.

Not modelled: a skipped buy frees a slot that another coin could have used, and changes which
wallets are dropped after three losses. Past data, not a forecast.

Usage: python research/run_exp040.py <follow-events.jsonl> [floor_usd]
"""

from __future__ import annotations

import json
import random
import statistics
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any

FROM = "2026-12-18T02:00"
MAX_X = 1000.0
FLOORS = (0, 10_000, 12_000, 14_000, 15_000, 16_000, 18_000, 20_000, 25_000)
Trade = dict[str, Any]


def trades(path: Path) -> list[Trade]:
    """Closed trades with the liquidity journaled at their buy, in order of opening."""
    opened, out = {}, []
    for line in path.read_text(encoding="utf-8").splitlines():
        e = json.loads(line)
        if e["type"] == "OPENED":
            opened[(e["mint"], e["ts"])] = e
        elif e["type"] == "CLOSED" and e["opened"] >= FROM:
            o = opened[(e["mint"], e["opened"])]
            if e["price"] > MAX_X * o["price"]:
                print(f"dropped, fake price: {e['mint'][:8]} bought {o['price']}, closed "
                      f"{e['price']}, booked ${e['pnl_usd']:+,.0f}")  # fmt: skip
                continue
            out.append({**e, "liq": float(o["liquidity_usd"]), "wallet": o["wallet"]})
    return sorted(out, key=lambda t: t["opened"])


def interval(rows: list[Trade], rng: random.Random) -> tuple[float, float]:
    """Bootstrap 95% range of the mean return, resampling whole hours."""
    hours = defaultdict(list)
    for t in rows:
        hours[t["opened"][:13]].append(t["pnl_pct"])
    groups = list(hours.values())
    means = sorted(
        statistics.mean(x for g in rng.choices(groups, k=len(groups)) for x in g)
        for _ in range(4000)
    )
    return means[100], means[3899]


def main(path: Path, floor: float) -> None:
    """Print the tables."""
    rng = random.Random(40)
    rows = trades(path)
    days = sorted({t["opened"][:10] for t in rows})
    print(f"{len(rows)} trades opened {rows[0]['opened'][:16]} to {rows[-1]['opened'][:16]} UTC")
    for f in FLOORS:
        kept = [t for t in rows if t["liq"] >= f]
        p = [t["pnl_pct"] for t in kept]
        lo, hi = interval(kept, rng)
        rugs = sum(t["reason"] == "rug" for t in kept) / len(kept)
        per_day = " ".join(
            f"{d[8:]}:{len(q)}/{statistics.mean(q):+.1f}" if q else f"{d[8:]}:0/-"
            for d in days
            for q in [[t["pnl_pct"] for t in kept if t["opened"][:10] == d]]
        )
        print(
            f">= ${f:>6,} n {len(p):3d} mean {statistics.mean(p):+6.2f}% [{lo:+.1f}, {hi:+.1f}] "
            f"without top 5 {statistics.mean(sorted(p)[:-5]):+6.2f}% rug {rugs:.0%} | {per_day}"
        )
    under = [t["pnl_pct"] for t in rows if t["liq"] < floor]
    over = [t["pnl_pct"] for t in rows if t["liq"] >= floor]
    gap = statistics.mean(over) - statistics.mean(under)
    pool, hits = under + over, 0
    for _ in range(10_000):
        rng.shuffle(pool)
        hits += statistics.mean(pool[: len(over)]) - statistics.mean(pool[len(over) :]) >= gap
    print(
        f"\nfloor ${floor:,.0f}: under n {len(under)} mean {statistics.mean(under):+.2f}% win "
        f"{sum(x > 0 for x in under) / len(under):.0%}; at or over n {len(over)} mean "
        f"{statistics.mean(over):+.2f}% win {sum(x > 0 for x in over) / len(over):.0%}; "
        f"gap {gap:+.2f} points, permutation p {hits / 10_000:.4f}"
    )
    for name, part in (("under", [t for t in rows if t["liq"] < floor]),
                       ("at or over", [t for t in rows if t["liq"] >= floor])):  # fmt: skip
        print(f"booked by the lane, {name}: ${sum(t['pnl_usd'] for t in part):+,.0f}")
    best_day = max(days, key=lambda d: sum(t["pnl_usd"] for t in rows if t["opened"][:10] == d))
    totals = defaultdict(float)
    for t in rows:
        totals[t["wallet"]] += t["pnl_usd"]
    top = max(totals, key=lambda w: totals[w])
    for name, part in (
        (f"without {best_day}", [t for t in rows if t["opened"][:10] != best_day]),
        (f"without wallet {top[:8]}", [t for t in rows if t["wallet"] != top]),
    ):
        for side, q in (("under", [t for t in part if t["liq"] < floor]),
                        ("at or over", [t for t in part if t["liq"] >= floor])):  # fmt: skip
            print(f"{name}, {side}: n {len(q)} mean "
                  f"{statistics.mean(t['pnl_pct'] for t in q):+.2f}% "
                  f"${sum(t['pnl_usd'] for t in q):+,.0f}")  # fmt: skip
    half = len(rows) // 2
    for name, part in (("first half", rows[:half]), ("second half", rows[half:])):
        a = [t["pnl_pct"] for t in part if t["liq"] < floor]
        b = [t["pnl_pct"] for t in part if t["liq"] >= floor]
        print(f"{name}: under {statistics.mean(a):+.2f}% (n {len(a)}), "
              f"over {statistics.mean(b):+.2f}% (n {len(b)})")  # fmt: skip


if __name__ == "__main__":
    main(Path(sys.argv[1]), float(sys.argv[2]) if len(sys.argv) > 2 else 16_000)
