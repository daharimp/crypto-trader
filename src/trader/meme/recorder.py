"""Meme coin data recorder (ADR-066): records, never trades.

Every cycle it may:

1. read the newest Solana pools and start tracking those with enough liquidity (``POOL_SEEN``);
2. snapshot price, liquidity, volume and buy/sell counts of tracked coins (``SNAPSHOT``);
3. read RugCheck safety at set ages (``SAFETY``);
4. read the pool's recent trades with buyer wallets at set ages (``TRADES``);
5. stop tracking coins older than the tracking window (``POOL_DONE``);
6. read the trades of coins a Moonbot account holds every couple of minutes (wallet watch,
   ADR-079), from the open positions in ``data/state/moonbot*-summary.json``.

Events go to ``data/meme/recorder/<YYYY-MM-DD>.jsonl`` (older days gzipped); the working state
(tracked pools, cursors, heartbeat) goes to ``data/state/meme-recorder.json``. A failing
source skips its job for this cycle and is retried later; it never stops the loop.
"""

from __future__ import annotations

import gzip
import json
import os
import shutil
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from functools import partial
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, ConfigDict, Field

from trader.meme.sources import DEX_BATCH, Sources

STATE_VERSION = 1
SEEN_KEEP = 20000  # pool addresses remembered so a pool is never tracked twice
TX_KEEP = 2000  # trade hashes remembered per pool so a trade is recorded once


class RecorderSettings(BaseModel):
    """``configs/meme/recorder.yaml``. Data collection only: no risk values live here."""

    model_config = ConfigDict(extra="forbid")

    new_pools_every_s: int = Field(gt=0)
    min_liquidity_usd: float = Field(ge=0)
    max_pool_age_min: int = Field(gt=0)
    max_tracked: int = Field(gt=0)
    track_hours: float = Field(gt=0)
    fast_snapshot_s: int = Field(gt=0)
    fast_for_min: int = Field(ge=0)
    slow_snapshot_s: int = Field(gt=0)
    safety_at_min: list[float] = Field(min_length=1)
    trades_at_min: list[float] = Field(min_length=1)
    max_jobs_per_cycle: int = Field(gt=0)
    cycle_s: float = Field(gt=0)
    rate_gaps_s: dict[str, float]
    # Rug scout (ADR-071): a pool whose liquidity falls below this share of its peak, or that
    # vanishes from DexScreener this many snapshots in a row, has rugged.
    rug_liquidity_fraction: float = Field(gt=0, lt=1)
    rug_missing_snapshots: int = Field(ge=1)
    rug_read_attempts: int = Field(ge=1)
    # A rugged pool stops being tracked this long after the rug (its post-rug reads done), so
    # dead coins do not hold tracking slots that new coins need (ADR-071).
    rug_keep_min: float = Field(ge=0)
    # Wallet watch (ADR-079): coins a Moonbot account holds get their trades read this often
    # (seconds), so a creator or scam-wallet sell shows up within minutes. 0 turns it off.
    watch_trades_every_s: float = Field(default=0, ge=0)


def load_settings(path: Path) -> RecorderSettings:
    """
    Load and validate the recorder settings.

    Args:
        path (Path): YAML file.

    Returns:
        RecorderSettings: Validated settings.

    Raises:
        FileNotFoundError: If the file is missing.
        pydantic.ValidationError: If a value is missing or invalid.
    """
    return RecorderSettings.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))


def _ts(value: Any) -> datetime | None:
    try:
        t = datetime.fromisoformat(str(value).replace("Z", "+00:00")) if value else None
    except ValueError:
        return None
    return t if t is None or t.tzinfo else t.replace(tzinfo=UTC)


class EventLog:
    """Appends events to one JSONL file per UTC day and gzips days that are over."""

    def __init__(self, folder: Path) -> None:
        """
        Create the log.

        Args:
            folder (Path): ``data/meme/recorder``.
        """
        self.folder = folder
        self._packed_for: str | None = None

    def write(self, now: datetime, events: list[dict[str, Any]]) -> None:
        """Append ``events`` (each gets ``ts``) to today's file."""
        if not events:
            return
        self.folder.mkdir(parents=True, exist_ok=True)
        day = now.strftime("%Y-%m-%d")
        with (self.folder / f"{day}.jsonl").open("a", encoding="utf-8") as fh:
            for e in events:
                fh.write(json.dumps({"ts": now.isoformat(), **e}, separators=(",", ":")) + "\n")
        self.pack(day)

    def pack(self, today: str) -> None:
        """Gzip every day file before ``today`` (once per day)."""
        if self._packed_for == today:
            return
        for f in sorted(self.folder.glob("*.jsonl")):
            if f.stem < today:
                with f.open("rb") as src, gzip.open(f.with_suffix(".jsonl.gz"), "wb") as dst:
                    shutil.copyfileobj(src, dst)
                f.unlink()
        self._packed_for = today


class Recorder:
    """The recording loop's state and one cycle of work."""

    def __init__(
        self,
        settings: RecorderSettings,
        sources: Sources,
        state_path: Path,
        log: EventLog,
        say: Callable[[str], None] = print,
    ) -> None:
        """
        Create a recorder and load its saved state, if any.

        Args:
            settings (RecorderSettings): Settings.
            sources (Sources): Data feeds.
            state_path (Path): ``data/state/meme-recorder.json``.
            log (EventLog): Event output.
            say (Callable[[str], None]): Status line output (container log).
        """
        self.s = settings
        self.src = sources
        self.state_path = state_path
        self.log = log
        self.say = say
        self.state: dict[str, Any] = {
            "state_version": STATE_VERSION,
            "pools": {},
            "seen": [],
            "last_new_pools_utc": None,
            "last_ok_utc": None,
            "last_cycle_utc": None,
            "counts": {},
            "failures": {},
        }
        if state_path.exists():
            self.state.update(json.loads(state_path.read_text(encoding="utf-8")))
        # Reason: a dict keeps insertion order, so trimming keeps the newest addresses.
        self._seen: dict[str, None] = dict.fromkeys(self.state["seen"])

    # -- helpers ---------------------------------------------------------------------------

    def _count(self, key: str, n: int = 1) -> None:
        self.state["counts"][key] = self.state["counts"].get(key, 0) + n

    def _call(self, name: str, fn: Callable[[], Any]) -> Any:
        """Run one fetch; a failure is counted and logged, and returns None."""
        try:
            out = fn()
        except Exception as exc:  # noqa: BLE001 - a free feed being down must not stop the loop
            self.state["failures"][name] = self.state["failures"].get(name, 0) + 1
            # Reason: plain words, no "ERROR"/"Exception:", so a flaky free API does not trip
            # the watchdog's log alert every 15 minutes; staleness is checked instead.
            code = getattr(exc, "code", None)
            why = f"{type(exc).__name__} {code}" if code else type(exc).__name__
            self.say(f"[meme recorder] {name} fetch failed ({why}), will retry")
            return None
        self.state["failures"][name] = 0
        return out

    def _age_min(self, pool: dict[str, Any], now: datetime) -> float:
        created = _ts(pool.get("created_utc")) or _ts(pool["seen_utc"]) or now
        return (now - created).total_seconds() / 60

    # -- one cycle -------------------------------------------------------------------------

    def run_once(self, now: datetime) -> list[dict[str, Any]]:
        """
        Do one cycle of due work and save the state.

        Args:
            now (datetime): Current time (aware).

        Returns:
            list[dict[str, Any]]: Events written this cycle.
        """
        events: list[dict[str, Any]] = []
        events += self._discover(now)
        events += self._expire(now)
        events += self._snapshots(now)
        events += self._checks(now, "safety", self.s.safety_at_min)
        events += self._checks(now, "trades", self.s.trades_at_min)
        events += self._rug_reads(now)
        events += self._watch(now)
        self.log.write(now, events)
        self.state["last_cycle_utc"] = now.isoformat()
        self._save()
        return events

    def _discover(self, now: datetime) -> list[dict[str, Any]]:
        last = _ts(self.state.get("last_new_pools_utc"))
        if last is not None and (now - last).total_seconds() < self.s.new_pools_every_s:
            return []
        pools = self._call("new_pools", self.src.new_pools)
        if pools is None:
            return []
        self.state["last_new_pools_utc"] = now.isoformat()
        self.state["last_ok_utc"] = now.isoformat()
        events: list[dict[str, Any]] = []
        tracked = self.state["pools"]
        for p in pools:
            if p["pool"] in self._seen:
                continue
            created = _ts(p.get("created_utc"))
            if created is not None and now - created > timedelta(minutes=self.s.max_pool_age_min):
                continue
            if (p.get("liquidity_usd") or 0.0) < self.s.min_liquidity_usd:
                # Reason: not remembered as seen, so it is picked up if liquidity arrives later.
                continue
            self._seen[p["pool"]] = None
            if len(tracked) >= self.s.max_tracked:
                self._count("skipped_full")
                continue
            tracked[p["pool"]] = {
                "token": p["token"],
                "created_utc": p.get("created_utc"),
                "seen_utc": now.isoformat(),
                "last_snap_utc": None,
                "peak_liquidity_usd": p.get("liquidity_usd"),
                "last_price_usd": p.get("price_usd"),
                "safety_done": 0,
                "trades_done": 0,
                "tx": [],
            }
            self._count("pools_seen")
            events.append({"type": "POOL_SEEN", **p})
        return events

    def _expire(self, now: datetime) -> list[dict[str, Any]]:
        events: list[dict[str, Any]] = []
        for addr, pool in list(self.state["pools"].items()):
            rug = _ts(pool.get("rug_utc"))
            rug_done = (
                rug is not None
                and not pool.get("rug_reads_left")
                and (now - rug).total_seconds() / 60 >= self.s.rug_keep_min
            )
            if rug_done or self._age_min(pool, now) >= self.s.track_hours * 60:
                events.append(
                    {
                        "type": "POOL_DONE",
                        "pool": addr,
                        "token": pool["token"],
                        "peak_liquidity_usd": pool.get("peak_liquidity_usd"),
                        "last_price_usd": pool.get("last_price_usd"),
                        "reason": "rugged" if rug_done else "tracking_window",
                    }
                )
                del self.state["pools"][addr]
        return events

    def _snapshots(self, now: datetime) -> list[dict[str, Any]]:
        due: list[tuple[str, dict[str, Any]]] = []
        for addr, pool in self.state["pools"].items():
            every = (
                self.s.fast_snapshot_s
                if self._age_min(pool, now) < self.s.fast_for_min
                else self.s.slow_snapshot_s
            )
            last = _ts(pool.get("last_snap_utc"))
            if last is None or (now - last).total_seconds() >= every:
                due.append((addr, pool))
        due.sort(key=lambda item: item[1].get("last_snap_utc") or "")
        events: list[dict[str, Any]] = []
        for i in range(0, min(len(due), DEX_BATCH * self.s.max_jobs_per_cycle), DEX_BATCH):
            batch = due[i : i + DEX_BATCH]
            tokens = [pool["token"] for _, pool in batch]
            found = self._call("pairs", partial(self.src.pairs, tokens))
            if found is None:
                break
            self.state["last_ok_utc"] = now.isoformat()
            for addr, pool in batch:
                snap = found.get(pool["token"])
                pool["last_snap_utc"] = now.isoformat()
                if snap is None:
                    # Reason: a coin that vanished from the index is itself a signal (rug,
                    # delisted pool); record it so replays see the gap, not silence.
                    events.append(
                        {"type": "SNAPSHOT", "pool": addr, "token": pool["token"], "missing": True}
                    )
                    pool["missing"] = pool.get("missing", 0) + 1
                    events += self._rug_check(addr, pool, None, now)
                    continue
                pool["missing"] = 0
                liq = snap.get("liquidity_usd")
                if liq is not None and liq > (pool.get("peak_liquidity_usd") or 0.0):
                    pool["peak_liquidity_usd"] = liq
                pool["last_price_usd"] = snap.get("price_usd")
                events.append({"type": "SNAPSHOT", "pool": addr, "token": pool["token"], **snap})
                events += self._rug_check(addr, pool, liq, now)
            self._count("snapshots", len(batch))
        return events

    def _checks(self, now: datetime, kind: str, marks: list[float]) -> list[dict[str, Any]]:
        """Run the safety or trades check of every pool that reached its next age mark."""
        done_key = f"{kind}_done"
        due = [
            (addr, pool)
            for addr, pool in self.state["pools"].items()
            if pool[done_key] < len(marks) and self._age_min(pool, now) >= marks[pool[done_key]]
        ]
        due.sort(key=lambda item: item[1]["seen_utc"])
        events: list[dict[str, Any]] = []
        for addr, pool in due[: self.s.max_jobs_per_cycle]:
            if kind == "safety":
                got = self._call("safety", partial(self.src.safety, pool["token"]))
            else:
                got = self._call("trades", partial(self.src.trades, addr))
            if got is None:
                break
            self.state["last_ok_utc"] = now.isoformat()
            check = pool[done_key]
            # Reason: skip marks already passed (a pool first seen late, or a long outage), so
            # each check runs once at the latest mark reached instead of several times now.
            age = self._age_min(pool, now)
            while pool[done_key] < len(marks) and age >= marks[pool[done_key]]:
                pool[done_key] += 1
            base = {"pool": addr, "token": pool["token"], "check": check, "age_min": round(age, 1)}
            if kind == "safety":
                events.append({"type": "SAFETY", **base, **got})
            else:
                known = set(pool["tx"])
                fresh = [t for t in got if t["tx"] not in known]
                pool["tx"] = (pool["tx"] + [t["tx"] for t in fresh])[-TX_KEEP:]
                events.append({"type": "TRADES", **base, "trades": fresh})
            self._count(kind)
        return events

    def _rug_check(
        self, addr: str, pool: dict[str, Any], liq: float | None, now: datetime
    ) -> list[dict[str, Any]]:
        """Flag a rug once, as it happens, and queue the post-rug reads (ADR-071)."""
        if pool.get("rug_utc"):
            return []
        peak = pool.get("peak_liquidity_usd") or 0.0
        if pool.get("missing", 0) >= self.s.rug_missing_snapshots:
            reason = "vanished"
        elif liq is not None and peak > 0 and liq < peak * self.s.rug_liquidity_fraction:
            reason = "liquidity_pulled"
        else:
            return []
        pool["rug_utc"], pool["rug_reads_left"] = now.isoformat(), self.s.rug_read_attempts
        self._count("rugs")
        return [
            {
                "type": "RUG_DETECTED",
                "pool": addr,
                "token": pool["token"],
                "reason": reason,
                "peak_liquidity_usd": peak,
                "liquidity_usd": liq,
                "age_min": round(self._age_min(pool, now), 1),
            }
        ]

    def _rug_reads(self, now: datetime) -> list[dict[str, Any]]:
        """
        Right after a rug, read RugCheck and the pool's last trades once more.

        Reason: the holders and the sellers at the moment of the rug are the wallets most
        likely to be behind it; the age-based reads can be hours old by then.
        """
        due = [(a, p) for a, p in self.state["pools"].items() if p.get("rug_reads_left")]
        events: list[dict[str, Any]] = []
        for addr, pool in due[: self.s.max_jobs_per_cycle]:
            pool["rug_reads_left"] -= 1
            safety = self._call("safety", partial(self.src.safety, pool["token"]))
            trades = self._call("trades", partial(self.src.trades, addr))
            base = {
                "pool": addr,
                "token": pool["token"],
                "check": "rug",
                "age_min": round(self._age_min(pool, now), 1),
            }
            if safety is not None:
                events.append({"type": "SAFETY", **base, **safety})
            if trades is not None:
                known = set(pool["tx"])
                fresh = [t for t in trades if t["tx"] not in known]
                pool["tx"] = (pool["tx"] + [t["tx"] for t in fresh])[-TX_KEEP:]
                events.append({"type": "TRADES", **base, "trades": fresh})
            if safety is not None and trades is not None:
                pool["rug_reads_left"] = 0
                self.state["last_ok_utc"] = now.isoformat()
        return events

    def _held(self) -> set[str]:
        """Pools any Moonbot account holds, from the summaries next to the recorder state."""
        held: set[str] = set()
        for path in self.state_path.parent.glob("moonbot*-summary.json"):
            try:
                summary = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue  # Reason: a summary being rewritten is read again next cycle
            held |= {p.get("pool") for p in summary.get("open") or [] if p.get("pool")}
        return held

    def _watch(self, now: datetime) -> list[dict[str, Any]]:
        every = self.s.watch_trades_every_s
        if every <= 0:
            return []
        due = []
        for addr in sorted(self._held()):
            pool = self.state["pools"].get(addr)
            last = pool and _ts(pool.get("watch_utc"))
            if pool and (last is None or (now - last).total_seconds() >= every):
                due.append((addr, pool))
        events: list[dict[str, Any]] = []
        for addr, pool in due[: self.s.max_jobs_per_cycle]:
            got = self._call("trades", partial(self.src.trades, addr))
            if got is None:
                break
            pool["watch_utc"] = self.state["last_ok_utc"] = now.isoformat()
            known = set(pool["tx"])
            fresh = [t for t in got if t["tx"] not in known]
            pool["tx"] = (pool["tx"] + [t["tx"] for t in fresh])[-TX_KEEP:]
            if fresh:
                base = {"pool": addr, "token": pool["token"], "check": "watch"}
                events.append(
                    {"type": "TRADES", **base, "age_min": round(self._age_min(pool, now), 1)}
                    | {"trades": fresh}
                )
            self._count("watch")
        return events

    def _save(self) -> None:
        self.state["seen"] = list(self._seen)[-SEEN_KEEP:]
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.state_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.state, separators=(",", ":")), encoding="utf-8")
        os.replace(tmp, self.state_path)  # Reason: atomic, a crash never half-writes state
