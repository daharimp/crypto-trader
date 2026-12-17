"""EXP-2026-034 ruin odds: one-year block bootstrap of each cell's daily returns (research).

Joins a cell's dev and hold daily equity (written by run_exp034.py), resamples 10-day blocks
into 10,000 one-year paths from $1,000, and reports the odds of ever falling below half and
below a tenth of the start, and the 10th/50th/90th percentile of the year-end balance.

Usage: python research/exp034_ruin.py <cache_dir> <account> <cell>[,...]
Past data, not a forecast.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np

BLOCK, DAYS, PATHS = 10, 365, 10_000


def returns(cache: Path, account: str, cell: str) -> tuple[np.ndarray, bool]:
    """Daily returns up to the first 30-day flat stretch (no contract fits any more)."""
    out, locked = [], False
    for w in ("dev", "hold"):
        d = json.loads((cache / f"daily-{account}-{w}-{cell}.json").read_text())
        v = np.array([d[k] for k in sorted(d)])
        v = np.insert(v, 0, 1000.0)
        r = v[1:] / np.maximum(v[:-1], 1e-9) - 1
        # Reason: a locked-out account sits flat; sampling those days into healthy paths
        # would make the deadliest cells look safer. Cut there and count it as ruin.
        flat = np.convolve((np.abs(r) < 1e-12).astype(int), np.ones(30, int), "valid")
        hit = np.flatnonzero(flat == 30)
        if len(hit):
            r, locked = r[: hit[0]], True
        out.append(r)
    return np.concatenate(out), locked


def ruin(r: np.ndarray, seed: int = 34) -> dict[str, float]:
    g = np.random.default_rng(seed)
    nb = DAYS // BLOCK + 1
    starts = g.integers(0, len(r) - BLOCK + 1, size=(PATHS, nb))
    idx = (starts[:, :, None] + np.arange(BLOCK)).reshape(PATHS, -1)[:, :DAYS]
    paths = 1000 * np.cumprod(1 + r[idx], axis=1)
    low = paths.min(axis=1)
    end = paths[:, -1]
    return {
        "p_below_500": float((low < 500).mean() * 100),
        "p_below_100": float((low < 100).mean() * 100),
        "p10_end": float(np.percentile(end, 10)),
        "median_end": float(np.median(end)),
        "p90_end": float(np.percentile(end, 90)),
    }


if __name__ == "__main__":
    cache, account = Path(sys.argv[1]), sys.argv[2]
    for cell in sys.argv[3].split(","):
        r, locked = returns(cache, account, cell)
        res = {"account": account, "cell": cell, "locked_out_in_replay": locked} | {
            k: round(v, 1) for k, v in ruin(r).items()
        }
        print(json.dumps(res), flush=True)
