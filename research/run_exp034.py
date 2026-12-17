"""EXP-2026-034: growing a $1,000 account faster on a US 10x venue (research, paper only).

Owner, 2026-12-17: going live with about $1,000 on Coinbase US perps (10x cap, BTC ETH SOL XRP,
about 0.02% a side with a $0.15 minimum per contract, hourly funding) and wants more profit
from the small account ("rags to riches"). Asked: bigger collateral share per trade, more or
fewer positions at once, more risk per trade, fewer or more coins, an all-in variant on the 1-2
best setups at full 10x, and whether 20x/50x would earn more ("smaller moves make more money,
just need a SL of 20-30%").

Base: the $500 twins (configs/perps/main-500.yaml on 4h, degen-500.yaml on 1h; ADR-075) at
$1,000 with Coinbase US contract sizes (BTC 0.01, ETH 0.1, SOL 5, XRP 500; whole contracts),
5 bps a side (0.02% fee, the $0.15 minimum on small contracts, a little slippage) and the
config's 0.0016%/h borrow standing in for funding. Setup score (ADR-054 composite) sizes each
trade inside the range, as live. Same loop as EXP-2026-033 (real ``PaperPerpsAccount``, live
trend signal, decide at the close, fill at the next open), no AI step and no reversal flip
(neither replays). Every trade keeps its stop.

Cells (``CELLS``) change only the named values. Fixed-leverage cells turn the volatility
buffer off so every trade opens at exactly that leverage, and lower the minimum liquidation
distance to 0.5% so 50x can open at all.

Usage: python research/run_exp034.py <data_dir> <cache_dir> <account> <window> <cell>[,...]
Prints one JSON line per cell. Past data, not a forecast.
"""

from __future__ import annotations

import bisect
import dataclasses
import json
import sys
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import exp023_lib as base
import exp024_lib as lib
import numpy as np

from trader.perps.math import PerpSide
from trader.perps.params import PerpsParams, load_perps_params
from trader.perps.simulator import PaperPerpsAccount

D = Decimal
H4, DAY = timedelta(hours=4), timedelta(days=1)
COINBASE = {"BTC": D("0.01"), "ETH": D("0.1"), "SOL": D(5), "XRP": D(500)}
# Not listed on Coinbase US perps: a what-if only, with the twins' contract sizes.
EXTRA = {"DOGE": D(5000), "LINK": D(50)}
ACCOUNTS = {"main": ("main-500.yaml", "4h"), "degen": ("degen-500.yaml", "1h")}
# Accounts replayed as their own config stands (balance, costs, contracts); only the coin list
# and the cap on open positions change (owner 2026-12-17: BTC/ETH/SOL on every perps bot).
NATIVE = {
    "main10k": ("jupiter.yaml", "4h"),
    "degen10k": ("jupiter-degen.yaml", "1h"),
    "spotperps10k": ("jupiter-spot-perps.yaml", "4h"),
    "main500": ("main-500.yaml", "4h"),
    "degen500": ("degen-500.yaml", "1h"),
    "spotperps500": ("spot-perps-500.yaml", "4h"),
}
SIX_10K = ("BTC", "ETH", "SOL", "XRP", "ZEC", "HYPE")
SIX_TWIN = ("BTC", "ETH", "SOL", "XRP", "DOGE", "LINK")
THREE = ("BTC", "ETH", "SOL")
NATIVE_CELLS: dict[str, tuple[tuple[str, ...] | None, int | None]] = {
    "NOW": (None, None),  # the account's own six coins
    "C3": (THREE, None),
    "C3_MAX2": (THREE, 2),
    "C3_MAX1": (THREE, 1),
    "C2": (("BTC", "ETH"), None),
}
WINDOWS = {
    "dev": (datetime(2020, 10, 1, tzinfo=UTC), datetime(2024, 1, 1, tzinfo=UTC)),
    "hold": (datetime(2024, 1, 1, tzinfo=UTC), datetime(2026, 11, 24, tzinfo=UTC)),
}
FOUR = ("BTC", "ETH", "SOL", "XRP")


def fixed(lev: int, **kw: Any) -> dict[str, Any]:
    """Every trade at exactly ``lev`` (no volatility buffer)."""
    return {
        "liquidation_buffer_daily_moves": None,
        "target_leverage": D(lev),
        "max_leverage": D(lev),
        "min_liquidation_distance_pct": D("0.5"),
        **kw,
    }


def rng(lo: float, hi: float) -> dict[str, Any]:
    return {
        "min_collateral_per_position_pct": D(str(lo)),
        "max_collateral_per_position_pct": D(str(hi)),
    }


# name -> (coins, overrides). The base is the twin at $1,000 on the four Coinbase coins.
CELLS: dict[str, tuple[tuple[str, ...], dict[str, Any]]] = {
    "CUR": (FOUR, {}),
    # bigger collateral share per trade (setup score still picks inside the range)
    "SIZE36": (FOUR, rng(9, 36)),
    "SIZE48": (FOUR, rng(12, 48)),
    # stop width as a share of collateral (risk per trade at the same size)
    "STOP20": (FOUR, {"stop_loss_pct_of_collateral": D(20)}),
    "STOP40": (FOUR, {"stop_loss_pct_of_collateral": D(40)}),
    # full 10x on every trade instead of the volatility buffer
    "FULL10": (FOUR, fixed(10)),
    "FULL10_S36": (FOUR, fixed(10, **rng(9, 36))),
    # positions at once and coin count
    "MAX2": (FOUR, {"max_open_positions": 2}),
    "COINS2": (("BTC", "ETH"), {}),
    "COINS6": (("BTC", "ETH", "SOL", "XRP", "DOGE", "LINK"), {}),
    "COINS6_S36": (("BTC", "ETH", "SOL", "XRP", "DOGE", "LINK"), rng(9, 36)),
    # smaller bets and fewer coins (added after the first table: every bigger bet lost)
    "HALF": (FOUR, rng(3, 12)),
    "COINS3": (("BTC", "ETH", "SOL"), {}),
    "COINS2_S36": (("BTC", "ETH"), rng(9, 36)),
    "COINS2_HALF": (("BTC", "ETH"), rng(3, 12)),
    "COINS2_MAX1": (("BTC", "ETH"), {"max_open_positions": 1}),
    # owner 2026-12-17: "add solana but don't trade them at the same time"
    "COINS3_MAX1": (("BTC", "ETH", "SOL"), {"max_open_positions": 1}),
    "COINS3_MAX2": (("BTC", "ETH", "SOL"), {"max_open_positions": 2}),
    # "rags to riches": most of the account on the 1-2 best setups at full 10x
    "CONC2": (FOUR, fixed(10, max_open_positions=2, **rng(30, 48))),
    "ALLIN1": (FOUR, fixed(10, max_open_positions=1, **rng(90, 90))),
    # leverage: owner's version (same collateral %, stop 30% of collateral -> tighter stop)
    "L10": (FOUR, fixed(10)),
    "L20": (FOUR, fixed(20)),
    "L50": (FOUR, fixed(50)),
    "L50_S20": (FOUR, fixed(50, stop_loss_pct_of_collateral=D(20))),
    # leverage at equal dollars at risk and the same 3% price stop: half the cash posted
    "L20_EQ": (FOUR, fixed(20, stop_loss_pct_of_collateral=D(60), **rng(3, 12))),
}


@dataclasses.dataclass
class Scores:
    """Precomputed inputs of the ADR-054 composite for one coin (float, by 4h index)."""

    close_t: list[datetime]  # close time of each 4h bar
    closes: np.ndarray
    er_pct: np.ndarray  # percentile of ER among the previous 540 values (nan -> 0.5)
    sma50: np.ndarray
    sma200: np.ndarray
    day_t: list[datetime]
    day_c: np.ndarray
    day_sma200: np.ndarray


def _sma(x: np.ndarray, n: int) -> np.ndarray:
    out = np.full(len(x), np.nan)
    if len(x) >= n:
        c = np.cumsum(np.insert(x, 0, 0.0))
        out[n - 1 :] = (c[n:] - c[:-n]) / n
    return out


def build_scores(bars: list[base.Row]) -> Scores:
    """ER percentile, 4h SMAs and daily SMA200 as the live score reads them."""
    t = [r[0] + H4 for r in bars]
    c = np.array([float(r[4]) for r in bars])
    n = 180
    er = np.full(len(c), np.nan)
    path = np.abs(np.diff(c))
    cp = np.cumsum(np.insert(path, 0, 0.0))
    for i in range(n, len(c)):
        travel = cp[i] - cp[i - n]
        if travel > 0:
            er[i] = abs(c[i] - c[i - n]) / travel
    pct = np.full(len(c), 0.5)
    for i in range(len(c)):
        if np.isnan(er[i]):
            continue
        prev = er[max(0, i - 540) : i]
        prev = prev[~np.isnan(prev)]
        if len(prev) >= 180:
            pct[i] = (np.sum(prev < er[i]) + np.sum(prev == er[i]) / 2) / len(prev)
    days: dict[date, float] = {}
    for r in bars:
        days[r[0].date()] = float(r[4])
    dk = sorted(days)
    dc = np.array([days[d] for d in dk])
    return Scores(
        t, c, pct, _sma(c, 50), _sma(c, 200),
        [datetime(d.year, d.month, d.day, tzinfo=UTC) + DAY for d in dk], dc, _sma(dc, 200),
    )  # fmt: skip


def score(s: Scores, at: datetime, side: PerpSide, others: list[PerpSide | None]) -> Decimal:
    """The ADR-054 composite from closed candles only."""
    i = bisect.bisect_right(s.close_t, at) - 1
    br = sum(1 for o in others if o == side) / len(others) if others else 0.5
    ts = float(s.er_pct[i]) if i >= 0 else 0.5
    long = side == PerpSide.LONG
    v1 = 0.5
    if i >= 0 and not np.isnan(s.sma200[i]) and s.sma50[i] != s.sma200[i]:
        v1 = float((s.sma50[i] > s.sma200[i]) == long)
    j = bisect.bisect_right(s.day_t, at) - 1
    v2 = 0.5
    if j >= 0 and not np.isnan(s.day_sma200[j]) and s.day_c[j] != s.day_sma200[j]:
        v2 = float((s.day_c[j] > s.day_sma200[j]) == long)
    return D(str(round((br + ts + (v1 + v2) / 2) / 3, 4)))


def run(
    params: PerpsParams, feed: lib.Feed, scores: dict[str, Scores], start: datetime, end: datetime
) -> tuple[dict[str, float], dict[date, float], list[dict[str, Any]]]:
    """The EXP-2026-033 loop (BASE exits) with the live setup score sizing each open."""
    coins = feed.coins
    sig, mov, step = feed.signals(), feed.moves(), base.STEP[feed.tf]
    times = feed.times[bisect.bisect_left(feed.times, start) : bisect.bisect_left(feed.times, end)]
    acct = PaperPerpsAccount.start(params, times[0])
    last_time = {m: feed.order[m][-1] for m in coins}
    last_close: dict[str, Decimal] = {}
    daily: dict[date, float] = {}
    peak, max_dd = acct.cash_usd, D(0)
    for n, t in enumerate(times):
        closes_at = t + step
        row = {m: feed.rows[m][t] for m in coins if t in feed.rows[m]}
        for m, r in row.items():
            last_close[m] = r[4]
        for m in [m for m in acct.positions if last_time[m] < t]:
            acct.close(m, last_close, closes_at, reason="DATA_ENDED")
        if n > 0:
            marks, favorable = dict(last_close), {}
            for m, p in acct.positions.items():
                if m in row:
                    long = p.side == PerpSide.LONG
                    marks[m] = row[m][3] if long else row[m][2]
                    favorable[m] = row[m][2] if long else row[m][3]
            acct.mark(
                marks, closes_at, opens={m: r[1] for m, r in row.items()},
                favorable=favorable, closes=dict(last_close),
            )  # fmt: skip
        px, tradable = dict(last_close), []
        for m in row:
            nxt = feed.rows[m].get(closes_at)
            if nxt is not None and n < len(times) - 1:
                px[m] = nxt[1]
                tradable.append(m)
        targets = {m: sig[m].get(t) for m in tradable}
        acct.confidence = {}
        for m, side in targets.items():
            held = acct.positions.get(m)
            if side is not None and (held is None or held.side != side):
                rest = [s for o, s in targets.items() if o != m]
                acct.confidence[m] = score(scores[m], closes_at, side, rest)
        # Reason: closes first so the cash and slots they free are there for this bar's
        # opens; then the best setups open first when slots or cash are short.
        closing = [
            m for m in tradable if m in acct.positions and acct.positions[m].side != targets[m]
        ]
        rest = sorted(
            (m for m in tradable if m not in closing),
            key=lambda m: -float(acct.confidence.get(m, D(0))),
        )
        for m in closing:
            acct.close(m, px, closes_at, reason="SIGNAL_CHANGED")
        for m in [*closing, *rest]:
            move = mov[m].get(t)
            if move is None:
                acct.daily_moves.pop(m, None)
            else:
                acct.daily_moves[m] = move
            acct.apply_signal(m, targets[m], px, closes_at)
        acct.check_day_loss(px, closes_at) if tradable else None
        equity = acct.equity(px)
        peak = max(peak, equity)
        if peak > 0:
            max_dd = max(max_dd, (peak - equity) / peak * 100)
        daily[(closes_at - timedelta(seconds=1)).date()] = float(equity)
    final = times[-1] + step
    for m in list(acct.positions):
        acct.close(m, last_close, final, reason="END_OF_REPLAY")
    daily[(final - timedelta(seconds=1)).date()] = float(acct.cash_usd)
    stats = base.summarize(acct, daily, max_dd, start, end)
    ev = acct.events
    closed = [e for e in ev if e["event"] == "CLOSED"]
    opened = [e for e in ev if e["event"] == "OPENED"]
    stats["trades_day"] = stats["trades"] / max((end - start).days, 1)
    stats["win_rate"] = sum(1 for e in closed if D(e["pnl_usd"]) > 0) / max(len(closed), 1) * 100
    stats["avg_lev"] = float(sum(D(e["leverage"]) for e in opened) / max(len(opened), 1))
    stats["avg_coll_pct"] = float(
        sum(D(e["collateral_usd"]) / D(e["size_usd"]) * D(e["leverage"]) for e in opened)
        / max(len(opened), 1)
    )  # = 1 when collateral x leverage = size; kept as a sanity check
    stats["halts"] = sum(1 for e in ev if e["event"] == "DAY_HALTED")
    eq = np.array([v for _, v in sorted(daily.items())])
    s0 = float(params.starting_collateral_usd)
    stats["min_equity"] = float(eq.min()) if len(eq) else s0
    return stats, daily, acct.events


def params_for(account: str, coins: tuple[str, ...], over: dict[str, Any]) -> PerpsParams:
    file, _ = ACCOUNTS[account]
    p = load_perps_params(None, file)
    sizes = {m: COINBASE.get(m) or EXTRA[m] for m in coins}
    p = dataclasses.replace(
        p,
        starting_collateral_usd=D(1000),
        markets={m: "" for m in coins},
        contract_sizes=sizes,
        # Reason: 0.02% with the $0.15 per-contract minimum is 2-5 bps on these contract
        # sizes (ETH 0.1 ~ $300 pays the minimum), plus about 1 bp of slippage.
        open_fee_bps=D(5),
        close_fee_bps=D(5),
        max_open_positions=len(coins),
        # Reason: the stops and liquidation rule bound risk; the notional cap must not be
        # what limits the bigger-size and higher-leverage cells.
        max_total_size_pct_of_equity=D(100_000),
        venue_max_leverage=D(100),
    )
    return dataclasses.replace(p, **over)


def native_params(account: str, coins: tuple[str, ...], cap: int | None) -> PerpsParams:
    p = load_perps_params(None, NATIVE[account][0])
    sizes = {m: v for m, v in (p.contract_sizes or {}).items() if m in coins} or None
    return dataclasses.replace(
        p,
        markets={m: "" for m in coins},
        contract_sizes=sizes,
        max_open_positions=cap or len(coins),
    )


def main_native(data: Path, cache: Path, account: str, window: str, cells: list[str]) -> None:
    """Replay a live account's own config with another coin list or open-position cap."""
    tf = NATIVE[account][1]
    start, end = WINDOWS[window]
    six = SIX_10K if account.endswith("10k") else SIX_TWIN
    feeds: dict[tuple[str, ...], lib.Feed] = {}
    sc: dict[str, Scores] = {}
    for cell in cells:
        coins, cap = NATIVE_CELLS[cell]
        coins = coins or six
        if coins not in feeds:
            feeds[coins] = lib.build_feed(data, tf, coins, cache)
        for m in coins:
            if m not in sc:
                sc[m] = build_scores(base.load(data, m, "4h"))
        stats, daily, _ = run(native_params(account, coins, cap), feeds[coins], sc, start, end)
        out = {"account": account, "window": window, "cell": cell}
        out |= {k: round(float(v), 3) for k, v in stats.items()}
        print(json.dumps(out), flush=True)
        (cache / f"daily-{account}-{window}-{cell}.json").write_text(
            json.dumps({str(k): v for k, v in sorted(daily.items())})
        )


def main(data: Path, cache: Path, account: str, window: str, cells: list[str]) -> None:
    if account in NATIVE:
        main_native(data, cache, account, window, cells)
        return
    _, tf = ACCOUNTS[account]
    start, end = WINDOWS[window]
    feeds: dict[tuple[str, ...], lib.Feed] = {}
    sc: dict[str, Scores] = {}
    for cell in cells:
        name, *mods = cell.split("+")
        coins, over = CELLS[name]
        if "F0" in mods:  # Reason: funding sensitivity, no carry cost at all.
            over = {**over, "borrow_rate_pct_per_hour": D(0)}
        if coins not in feeds:
            feeds[coins] = lib.build_feed(data, tf, coins, cache)
        for m in coins:
            if m not in sc:
                sc[m] = build_scores(base.load(data, m, "4h"))
        stats, daily, _ = run(params_for(account, coins, over), feeds[coins], sc, start, end)
        out = {"account": account, "window": window, "cell": cell}
        out |= {k: round(float(v), 3) for k, v in stats.items()}
        print(json.dumps(out), flush=True)
        dump = cache / f"daily-{account}-{window}-{cell}.json"
        dump.write_text(json.dumps({str(k): v for k, v in sorted(daily.items())}))


if __name__ == "__main__":
    main(Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3], sys.argv[4], sys.argv[5].split(","))
