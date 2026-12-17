"""EXP-2026-034 follow-up: why the 50x cells failed, trade by trade (research).

For each trade of a cell (run_exp034 cells, replayed again): the stop distance from entry,
hours held, how it ended, its best move in R before it ended (MFE, 1h candles), whether a
stopped trade's direction was right after all (price reached 2R from entry within 3 days of
the stop), and fees plus carry in R.

Usage: python research/exp034_diag50x.py <data_dir> <cache_dir> <account> <window> <cell>[,...]
Past data, not a forecast.
"""

from __future__ import annotations

import bisect
import json
import sys
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from statistics import median

import exp023_lib as base
import exp024_lib as lib
import run_exp034 as x

H1 = timedelta(hours=1)


def main(data: Path, cache: Path, account: str, window: str, cells: list[str]) -> None:
    _, tf = x.ACCOUNTS[account]
    start, end = x.WINDOWS[window]
    hourly = {m: base.load(data, m, "1h") for m in x.FOUR}
    hidx = {m: [r[0] for r in hourly[m]] for m in x.FOUR}
    feed = lib.build_feed(data, tf, x.FOUR, cache)
    sc = {m: x.build_scores(base.load(data, m, "4h")) for m in x.FOUR}
    for cell in cells:
        coins, over = x.CELLS[cell]
        params = x.params_for(account, coins, over)
        _, _, events = x.run(params, feed, sc, start, end)
        open_: dict[str, dict] = {}
        trades = []
        for e in events:
            m = e.get("market")
            if e["event"] == "OPENED":
                open_[m] = {**e, "fees": Decimal(e["fee_usd"]), "tp": 0}
            elif e["event"] == "TAKE_PROFIT" and m in open_:
                open_[m]["tp"] += 1
            elif e["event"] in ("CLOSED", "LIQUIDATED") and m in open_:
                o = open_.pop(m)
                o["exit_at"], o["reason"] = e["at_utc"], e.get("reason", e["event"])
                o["fees"] += Decimal(e.get("fees_usd", "0"))
                trades.append(o)
        rows = []
        for o in trades:
            m, long = o["market"], o["side"] == "long"
            entry, stop = Decimal(o["entry"]), Decimal(o["stop_price"])
            r = abs(entry - stop)
            risk_usd = r / entry * Decimal(o["size_usd"])
            t0 = datetime.fromisoformat(o["at_utc"])
            t1 = datetime.fromisoformat(o["exit_at"])
            i0 = bisect.bisect_left(hidx[m], t0)
            i1 = bisect.bisect_left(hidx[m], t1)
            bars = hourly[m][i0:i1]
            best = (
                max((b[2] - entry if long else entry - b[3]) for b in bars) if bars else Decimal(0)
            )
            later = hourly[m][i1 : i1 + 72]
            tp1 = entry + 2 * r if long else entry - 2 * r
            right = any((b[2] >= tp1) if long else (b[3] <= tp1) for b in later)
            rows.append(
                {
                    "stop_pct": float(r / entry * 100),
                    "hours": (t1 - t0) / H1,
                    "reason": o["reason"],
                    "mfe_r": float(best / r) if r > 0 else 0.0,
                    "tp_hits": o["tp"],
                    "right_after_stop": right and o["reason"] == "STOP_LOSS",
                    "cost_r": float(o["fees"] / risk_usd) if risk_usd > 0 else 0.0,
                }
            )
        n = max(len(rows), 1)
        stops = [r for r in rows if r["reason"] == "STOP_LOSS"]
        out = {
            "account": account,
            "window": window,
            "cell": cell,
            "trades": len(rows),
            "median_stop_pct": round(median(r["stop_pct"] for r in rows), 2),
            "stopped_pct": round(len(stops) / n * 100, 1),
            "median_hours_to_stop": round(median(r["hours"] for r in stops), 1) if stops else None,
            "stopped_within_4h_pct": round(sum(r["hours"] <= 4 for r in stops) / n * 100, 1),
            "reached_1r_pct": round(sum(r["mfe_r"] >= 1 for r in rows) / n * 100, 1),
            "reached_2r_tp1_pct": round(sum(r["mfe_r"] >= 2 for r in rows) / n * 100, 1),
            "stopped_then_went_2r_within_3d_pct": round(
                sum(r["right_after_stop"] for r in rows) / max(len(stops), 1) * 100, 1
            ),
            "median_cost_r": round(median(r["cost_r"] for r in rows), 3),
            "median_hours_held": round(median(r["hours"] for r in rows), 1),
        }
        print(json.dumps(out), flush=True)


if __name__ == "__main__":
    main(Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3], sys.argv[4], sys.argv[5].split(","))
