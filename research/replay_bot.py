"""Replay main, degen or spot-perps as configured today against named setting changes (ADR-107).

A thin wrapper around the EXP-2026-045 replay: the real ``PaperPerpsAccount`` and config file,
positions sized by the setup score, decide at the close, fill at the next open. Get the
candles first with ``research/fetch_history.py``.

    uv run python research/replay_bot.py main
    uv run python research/replay_bot.py degen --change "wide:liquidation_buffer_daily_moves=4" \\
        --change "half:size=0.5"
    uv run python research/replay_bot.py main --loss-limit 15
    uv run python research/replay_bot.py main --change "wide:..." --forward

A change is ``name:key=value[,key=value]``. Keys are the ``risk`` and ``costs`` keys of the
config file, ``trend_read``, and ``size`` (a multiple of both collateral percentages); ``off``
removes an optional setting. The config file is only read: changes live in memory and pass the
same validation as the file (so no account can run without a stop).

Windows: ``dev`` 2020-10..2023, ``hold`` 2024-01..2026-11-23 (reused by 20+ experiments, so a
second look and not a clean test) and ``recent`` 2026-11-24 to the last candle. Prices from
2027-01-01 on are sealed: only ``--forward`` reads them, once per candidate, and it records the
opening in ``experiments/LEDGER.md`` before it runs.

Pass rule, printed before any run (change it with --sharpe-gain / --dd-slack, before the run):
against today's settings, Sharpe higher and max drawdown at most 2 points deeper in dev and in
hold, and ``recent`` does not end lower. ``--forward`` applies the Sharpe and drawdown parts.

``--loss-limit P`` finds the largest bet size, in whole percent of today's and never above it,
whose worst drop in dev and in hold stays under P%. Drops are measured at bar closes on past
data; a future drop can be larger.

Not modelled: the AI step, chart-based TP1 (its fixed R is used), the small reversal flip, the
coded turn exit, funding (the config's hourly fee is charged). Past data, not a forecast.
"""

from __future__ import annotations

import argparse
import multiprocessing
import sys
from collections.abc import Callable
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

import exp023_lib as base
import exp024_lib as lib
import run_exp039 as x39
import run_exp045 as x45

from trader.perps.params import (
    PerpsConfigFile,
    PerpsConfigUnresolvedError,
    PerpsParams,
    load_perps_file,
    resolve,
)

DATA = Path("data/history")
LEDGER = Path(__file__).resolve().parents[1] / "experiments" / "LEDGER.md"
SEAL = datetime(2027, 1, 1, tzinfo=UTC)
SIZE_KEYS = ("min_collateral_per_position_pct", "max_collateral_per_position_pct")
NOT_MODELLED = (
    "take_profit_1_chart_max_r",
    "reversal_breakout_bars",
    "turn_exit",
    "ai_decisions",
    "ai_authority",
)
Stats = dict[str, float]
Change = dict[str, str]


@dataclass(frozen=True)
class Rule:
    """What a change must do against today's settings."""

    sharpe_gain: float = 0.0
    dd_slack: float = 2.0

    def __str__(self) -> str:
        return (
            f"Sharpe more than {self.sharpe_gain:g} higher and max drawdown at most "
            f"{self.dd_slack:g} points deeper in each long window; recent does not end lower"
        )

    def failures(self, now: dict[str, Stats], new: dict[str, Stats]) -> list[str]:
        """The parts of the rule the change misses; empty means it passes."""
        out = []
        for w, b in now.items():
            c = new[w]
            if w == "recent":
                if c["end"] < b["end"]:
                    out.append("recent ends lower")
                continue
            if not c["sharpe"] - b["sharpe"] > self.sharpe_gain:
                out.append(f"{w} Sharpe")
            if c["dd"] - b["dd"] > self.dd_slack:
                out.append(f"{w} drawdown")
        return out


def parse_change(text: str) -> tuple[str, Change]:
    """Split ``name:key=value,key=value``."""
    name, _, rest = text.partition(":")
    pairs = [p.partition("=") for p in rest.split(",")]
    if "|" in name or "\n" in name:
        raise ValueError(
            f"a change's name goes into a table row, so no '|' or line break: {name!r}"
        )
    if not name.strip() or any(not k.strip() or not v.strip() for k, _, v in pairs):
        raise ValueError(f"write a change as name:key=value[,key=value], got {text!r}")
    return name.strip(), {k.strip(): v.strip() for k, _, v in pairs}


def changed(cfg: PerpsConfigFile, change: Change) -> PerpsParams:
    """Today's file with the change applied in memory, validated like the file itself."""
    raw = cfg.model_dump()
    for key, text in change.items():
        if key in NOT_MODELLED:
            raise ValueError(f"{key} is not modelled by the replay, so changing it shows nothing")
        if key == "trend_read":
            raw[key] = None if text == "off" else text
            continue
        if text == "off":
            if raw["risk"].pop(key, None) is None:
                raise ValueError(f"{key} is not a risk setting of this account")
            continue
        try:
            number = Decimal(text)
        except InvalidOperation:
            raise ValueError(f"{key}: {text!r} is not a number") from None
        if key == "size":
            if number <= 0:
                raise ValueError("size must be positive")
            for k in SIZE_KEYS:
                if k in raw["risk"]:
                    raw["risk"][k]["value"] *= number
            continue
        group = raw["costs"] if key in raw["costs"] else raw["risk"]
        # Reason: a research value in memory; the marker never reaches a config file.
        made_up = {"status": "approved", "ref": "replay", "approved_by": "x", "approved_on": "x"}
        group[key] = {**group.get(key, made_up), "value": number}
    return resolve(PerpsConfigFile.model_validate(raw))


def largest_size(drop: Callable[[int], float], limit: float) -> int | None:
    """
    Largest whole percent of today's size whose worst drop is under ``limit``.

    Bisects, so it assumes a smaller bet does not drop more; the size returned was itself
    replayed, and so was the one a percent above it (unless that is over 100).

    Args:
        drop (Callable[[int], float]): Worst drop in % at a size in % of today's.
        limit (float): Accepted drop in %.

    Returns:
        int | None: 1 to 100, or None when even 1% drops too far.
    """
    if drop(100) < limit:
        return 100
    low, high = 0, 100
    while high - low > 1:
        mid = (low + high) // 2
        low, high = (mid, high) if drop(mid) < limit else (low, mid)
    return low or None


def same_settings(cfg: PerpsConfigFile, a: Change, b: Change) -> bool:
    """Whether two changes give the same account, however they are written (0.5, 0.50, 5e-1)."""
    if a == b:
        return True
    try:
        return changed(cfg, a) == changed(cfg, b)
    except ValueError:  # an old row that today's file no longer accepts
        return False


def open_forward(
    ledger: Path, cfg: PerpsConfigFile, account: str, name: str, change: Change, end: datetime
) -> None:
    """Record the one look a candidate gets at the sealed window; refuse a second one."""
    row_change = dict(change)
    if row_change.pop("size", None):
        # Reason: a multiple means another bet once the file's own size changes (as in ADR-102).
        p = changed(cfg, change)
        for k in SIZE_KEYS:
            if (pct := getattr(p, k)) is not None:
                row_change[k] = f"{pct.normalize():f}"
    settings = " ".join(f"{k}={v}" for k, v in sorted(row_change.items()))
    text = ledger.read_text(encoding="utf-8")
    for line in text.partition("## Sealed window openings")[2].splitlines():
        cells = [c.strip() for c in line.strip("|").split("|")]
        if len(cells) < 4 or cells[1] != account:
            continue
        earlier = {k: v for k, _, v in (p.partition("=") for p in cells[3].split())}
        if cells[2] == name or same_settings(cfg, earlier, change):
            raise ValueError(f"the sealed window was already opened for this candidate: {line}")
    row = f"| {datetime.now(UTC):%Y-%m-%d} | {account} | {name} | {settings} | {end:%Y-%m-%d} | |"
    ledger.write_text(f"{text.rstrip()}\n{row}\n", encoding="utf-8")


class Replayer:
    """One account's candles, signals and scores, shared by every run (and forked worker)."""

    def __init__(self, account: str, data: Path, coins: list[str] | None) -> None:
        file, tf = x39.ACCOUNTS[account]
        self.cfg = load_perps_file(None, file)
        self.coins = tuple(coins or [m.market for m in self.cfg.markets])
        x39.COINS = self.coins  # type: ignore[assignment]
        self.feed = lib.build_feed(data, tf, self.coins, data / "cache")
        start, need = x45.WINDOWS["dev"][0], x45.WINDOWS["hold"][1]
        times = self.feed.times
        if not times or times[0] > start or times[-1] < need:
            # Reason: a half-empty window would still print a full-looking yearly return.
            have = f"{times[0]:%Y-%m-%d} to {times[-1]:%Y-%m-%d}" if times else "nothing"
            raise ValueError(
                f"the candles ({have}) do not cover {start:%Y-%m-%d} to {need:%Y-%m-%d}; "
                "run research/fetch_history.py"
            )
        self.end = times[-1] + base.STEP[tf]
        self.windows = {
            "dev": x45.WINDOWS["dev"],
            "hold": x45.WINDOWS["hold"],
            "recent": (x45.WINDOWS["hold"][1], min(self.end, SEAL)),
        }
        self.parts = {m: x39.score_parts(data, m) for m in self.coins}
        # Reason: worked out before the workers fork, so each of them inherits the result.
        self.sig = {"closed": x39.completed_only(self.feed), None: self.feed.signals()}
        self.feed.moves()

    def run(self, change: Change, window: str) -> Stats:
        """Replay one change over one window."""
        params = changed(self.cfg, change)
        sig = self.sig[params.trend_read]
        acct = x39.ScoredAccount
        acct.parts, acct.sig, acct.floor = self.parts, sig, 0.0
        acct.step = base.STEP[self.feed.tf]
        lib.PaperPerpsAccount = acct  # type: ignore[misc]
        stats = lib.run(params, self.feed, *self.windows[window], signals=sig).stats
        stats["total"] = (stats["end"] / float(params.starting_collateral_usd) - 1) * 100
        return stats


_REPLAYER: Replayer | None = None


def _job(args: tuple[Change, str]) -> Stats:
    assert _REPLAYER is not None
    return _REPLAYER.run(*args)


def table(results: dict[str, dict[str, Stats]]) -> str:
    """Return, Sharpe, max drawdown and trades per settings and window."""
    lines = [
        f"{'settings':<16}{'window':<9}{'%/yr':>8}{'total %':>10}{'Sharpe':>8}{'max DD %':>10}{'trades':>8}"
    ]
    for name, by_window in results.items():
        for w, s in by_window.items():
            # Reason: a few weeks turned into a yearly rate would only mislead.
            yearly = "-" if w == "recent" else f"{s['cagr']:.1f}"
            lines.append(
                f"{name:<16}{w:<9}{yearly:>8}{s['total']:>10.1f}{s['sharpe']:>8.2f}"
                f"{s['dd']:>10.1f}{s['trades']:>8.0f}"
            )
    return "\n".join(lines)


def loss_limit(pool: Any, cfg: PerpsConfigFile, name: str, change: Change, limit: float) -> str:
    """Find the largest size for one set of settings and describe it."""
    seen: dict[int, list[Stats]] = {}
    factor = Decimal(change.get("size", "1"))

    def at(pct: int) -> Change:
        return {**change, "size": str(factor * pct / 100)}

    def drop(pct: int) -> float:
        seen[pct] = list(pool.map(_job, [(at(pct), "dev"), (at(pct), "hold")]))
        return max(s["dd"] for s in seen[pct])

    pct = largest_size(drop, limit)
    if pct is None:
        return f"{name}: even 1% of the bet size drops {limit:g}% or more"
    p = changed(cfg, at(pct))
    low, high = p.min_collateral_per_position_pct, p.max_collateral_per_position_pct
    dev, hold = seen[pct]
    capped = " (the full size; larger is not tried)" if pct == 100 else ""
    return (
        f"{name}: largest bet size under a {limit:g}% drop is {pct}% of its size{capped}, "
        f"{f'{low.normalize():f}-' if low else ''}{high.normalize():f}% of equity a trade. "
        f"Worst drop dev {dev['dd']:.1f}%, hold {hold['dd']:.1f}%; "
        f"return dev {dev['cagr']:.1f}%/yr, hold {hold['cagr']:.1f}%/yr"
    )


def main(argv: list[str]) -> int:
    """Run the replays; exit 2 on a request that cannot be answered, 3 on an unresolved value."""
    p = argparse.ArgumentParser(description="Replay a perps bot against setting changes")
    p.add_argument("account", choices=sorted(x39.ACCOUNTS))
    p.add_argument("--change", action="append", default=[], metavar="NAME:KEY=VALUE[,...]")
    p.add_argument("--data", type=Path, default=DATA)
    p.add_argument("--coins", help="default: the account's own coins")
    p.add_argument("--sharpe-gain", type=float, default=Rule.sharpe_gain)
    p.add_argument("--dd-slack", type=float, default=Rule.dd_slack)
    p.add_argument("--loss-limit", type=float, metavar="PCT")
    p.add_argument("--forward", action="store_true", help="open the sealed window, once")
    p.add_argument("--jobs", type=int, default=4)
    a = p.parse_args(argv)
    global _REPLAYER
    try:
        changes = dict(parse_change(c) for c in a.change)
        if len(changes) != len(a.change) or "today" in changes:
            raise ValueError("every change needs its own name, other than 'today'")
        if a.forward and (len(changes) != 1 or a.loss_limit is not None):
            raise ValueError("--forward takes exactly one --change and no --loss-limit")
        if a.loss_limit is not None and not 0 < a.loss_limit < 100:
            raise ValueError("--loss-limit is a drop in %, between 0 and 100")
        cfg = load_perps_file(None, x39.ACCOUNTS[a.account][0])
        today = resolve(cfg)
        for c in changes.values():
            changed(cfg, c)
        rep = _REPLAYER = Replayer(a.account, a.data, a.coins and a.coins.upper().split(","))
        if a.forward:
            if rep.end <= SEAL:
                raise ValueError(f"no candles after {SEAL:%Y-%m-%d} yet; nothing was opened")
            rep.windows = {"forward": (SEAL, rep.end)}
            open_forward(LEDGER, cfg, a.account, *next(iter(changes.items())), rep.end)
    except PerpsConfigUnresolvedError as e:
        print(e, file=sys.stderr)
        return 3
    except FileNotFoundError as e:
        print(f"{e.filename} is missing; run research/fetch_history.py", file=sys.stderr)
        return 2
    except ValueError as e:
        print(e, file=sys.stderr)
        return 2
    off = [k for k in NOT_MODELLED if getattr(today, k)]
    print(
        f"{a.account} config v{cfg.version}, coins {','.join(rep.coins)}; past data, not a forecast"
    )
    print(f"On in the live bot but not modelled: {', '.join(off) or 'nothing'}")
    for m in rep.coins:
        first = rep.feed.order[m][0]
        if first >= x45.WINDOWS["dev"][0]:
            print(f"{m} has candles only from {first:%Y-%m-%d}; it is not traded before that")
    with ProcessPoolExecutor(a.jobs, mp_context=multiprocessing.get_context("fork")) as pool:
        if a.loss_limit is not None:
            for name, c in (changes or {"today": {}}).items():
                print(loss_limit(pool, cfg, name, c, a.loss_limit), flush=True)
            return 0
        rule = Rule(a.sharpe_gain, a.dd_slack)
        if changes:
            print(f"Rule, fixed {datetime.now(UTC):%Y-%m-%d %H:%M} UTC before the runs: {rule}")
        cells = {"today": {}, **changes}
        todo = [(c, w) for c in cells.values() for w in rep.windows]
        done = iter(list(pool.map(_job, todo)))
    results = {name: {w: next(done) for w in rep.windows} for name in cells}
    print(table(results))
    for name in changes:
        why = rule.failures(results["today"], results[name])
        print(f"{name}: {'FAIL (' + ', '.join(why) + ')' if why else 'PASS'}")
    if changes:
        print(f"{len(changes)} change(s) tried. Add a line to experiments/LEDGER.md.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
