"""Meme recorder panel for the dashboard (ADR-068): reads what the recorder saved, never more.

The recorder (ADR-066) keeps its working state in ``data/state/meme-recorder.json`` and its
events in ``data/meme/recorder/<YYYY-MM-DD>.jsonl``. This module reads both, read-only, and
builds one small summary: is the recorder healthy, how much has it collected, and the coins it
is following now with their latest snapshot and safety read. It never calls a network source.
"""

from __future__ import annotations

import gzip
import json
import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

# Reason: a full day of snapshots can reach ~150 MB; on the first read only the last part is
# parsed for snapshots, while the much rarer POOL_SEEN and SAFETY lines are found by a cheap
# substring test over the whole file.
SNAPSHOT_TAIL_BYTES = 8 * 1024 * 1024
HEALTHY_WITHIN_MIN = 20  # the recorder's own alert fires after 20 min without a good fetch
POOLS_SHOWN = 60
_KEEP = ("POOL_SEEN", "SNAPSHOT", "SAFETY")
SNAP_FIELDS = (
    "price_usd",
    "liquidity_usd",
    "market_cap_usd",
    "fdv_usd",
    "volume_h1_usd",
    "buys_h1",
    "sells_h1",
    "change_m5_pct",
    "change_h1_pct",
    "dex",
    "missing",
)
SAFETY_FIELDS = (
    "score_normalised",
    "rugged",
    "mint_authority_revoked",
    "freeze_authority_revoked",
    "top10_pct_ex_pools",
    "lp_locked_pct",
    "total_holders",
    "insiders_detected",
)


def _ts(value: Any) -> datetime | None:
    try:
        t = datetime.fromisoformat(str(value).replace("Z", "+00:00")) if value else None
    except ValueError:
        return None
    return t if t is None or t.tzinfo else t.replace(tzinfo=UTC)


class MemeFeed:
    """Incremental, read-only reader of the recorder's state and today's event log."""

    def __init__(self, state_path: Path, log_dir: Path) -> None:
        """
        Remember where the recorder writes.

        Args:
            state_path (Path): ``data/state/meme-recorder.json``.
            log_dir (Path): ``data/meme/recorder``.
        """
        self.state_path = state_path
        self.log_dir = log_dir
        self._file: Path | None = None
        self._offset = 0
        self.names: dict[str, str] = {}
        self.snaps: dict[str, dict[str, Any]] = {}
        self.safety: dict[str, dict[str, Any]] = {}
        self._lock = threading.Lock()
        self._read_yesterday = False

    def _take(self, e: dict[str, Any]) -> None:
        pool, kind = e.get("pool"), e.get("type")
        if not isinstance(pool, str):
            return
        if kind == "POOL_SEEN":
            self.names[pool] = str(e.get("name") or "")[:80]
        elif kind == "SNAPSHOT":
            self.snaps[pool] = {k: e.get(k) for k in SNAP_FIELDS if e.get(k) is not None}
        elif kind == "SAFETY":
            s = {k: e.get(k) for k in SAFETY_FIELDS}
            s["risks"] = [str(r.get("name")) for r in e.get("risks") or [] if isinstance(r, dict)]
            self.safety[pool] = s

    def _read_old(self, day: str) -> None:
        """
        Names and safety reads from yesterday's log, once, after the dashboard starts.

        Reason: the recorder follows each coin for 24 hours, so most coins it follows just
        after midnight UTC were first seen yesterday; their snapshots are skipped (today's are
        newer) and the file may already be gzipped.
        """
        for f in (self.log_dir / f"{day}.jsonl", self.log_dir / f"{day}.jsonl.gz"):
            if not f.is_file():
                continue
            opener = gzip.open if f.suffix == ".gz" else open
            try:
                with opener(f, "rb") as fh:
                    for raw in fh:
                        if b'"POOL_SEEN"' not in raw and b'"SAFETY"' not in raw:
                            continue
                        try:
                            e = json.loads(raw)
                        except ValueError:
                            continue
                        if isinstance(e, dict):
                            self._take(e)
            except (OSError, EOFError):
                continue
            return

    def _read_log(self, today: str) -> None:
        """Read the new lines of today's log (all of it the first time)."""
        f = self.log_dir / f"{today}.jsonl"
        if f != self._file:
            self._file, self._offset = f, 0
        if not f.is_file():
            return
        size = f.stat().st_size
        if size < self._offset:  # Reason: the file was replaced; start it again.
            self._offset = 0
        tail_from = max(self._offset, size - SNAPSHOT_TAIL_BYTES)
        with f.open("rb") as fh:
            fh.seek(self._offset)
            pos = self._offset
            for raw in fh:
                start, pos = pos, pos + len(raw)
                if not raw.endswith(b"\n"):
                    pos = start  # Reason: a half-written last line is read next time.
                    break
                if start < tail_from and b'"SNAPSHOT"' in raw:
                    continue
                if not any(k.encode() in raw for k in _KEEP):
                    continue
                try:
                    e = json.loads(raw)
                except ValueError:
                    continue
                if isinstance(e, dict):
                    self._take(e)
            self._offset = pos

    def _catch_up(self, now: datetime) -> None:
        if not self._read_yesterday:
            self._read_yesterday = True
            self._read_old((now - timedelta(days=1)).strftime("%Y-%m-%d"))
        self._read_log(now.strftime("%Y-%m-%d"))

    def lookup(self, now: datetime | None = None) -> tuple[dict[str, str], dict[str, Any]]:
        """
        Coin names and latest prices by pool, after reading any new log lines.

        Args:
            now (datetime | None): Current time (tests pass one).

        Returns:
            tuple[dict[str, str], dict[str, Any]]: ``(names, prices)``, copies.
        """
        with self._lock:
            self._catch_up(now or datetime.now(UTC))
            prices = {p: s.get("price_usd") for p, s in self.snaps.items()}
            return dict(self.names), prices

    def payload(self, now: datetime | None = None) -> dict[str, Any] | None:
        """
        The recorder summary, or None when the recorder has never run here.

        Args:
            now (datetime | None): Current time (tests pass one).

        Returns:
            dict[str, Any] | None: Health, counts, failures and the followed coins.
        """
        now = now or datetime.now(UTC)
        if not self.state_path.is_file():
            return None
        state = json.loads(self.state_path.read_text(encoding="utf-8"))
        with self._lock:
            self._catch_up(now)
            pools = state.get("pools") or {}
            # Reason: forget coins the recorder stopped following, so memory stays bounded.
            for d in (self.names, self.snaps, self.safety):
                for gone in [p for p in d if p not in pools]:
                    del d[gone]
            rows = [self._row(addr, p, now) for addr, p in pools.items()]
        rows.sort(key=lambda r: r.get("peak_liquidity_usd") or 0.0, reverse=True)
        last_ok = _ts(state.get("last_ok_utc"))
        quiet = None if last_ok is None else (now - last_ok).total_seconds() / 60
        return {
            "healthy": quiet is not None and quiet < HEALTHY_WITHIN_MIN,
            "minutes_since_ok": None if quiet is None else round(quiet, 1),
            "last_cycle_utc": state.get("last_cycle_utc"),
            "last_ok_utc": state.get("last_ok_utc"),
            "tracked": len(pools),
            "counts": state.get("counts") or {},
            "failures": state.get("failures") or {},
            "flags": {
                "rugged": sum(1 for r in rows if r.get("rugged")),
                "vanished": sum(1 for r in rows if r.get("missing")),
                "liquidity_down_80": sum(
                    1 for r in rows if (r.get("liquidity_from_peak_pct") or 0) <= -80
                ),
            },
            "pools": rows[:POOLS_SHOWN],
        }

    def _row(self, addr: str, p: dict[str, Any], now: datetime) -> dict[str, Any]:
        created = _ts(p.get("created_utc")) or _ts(p.get("seen_utc"))
        snap, safe = self.snaps.get(addr, {}), self.safety.get(addr, {})
        peak, liq = p.get("peak_liquidity_usd"), snap.get("liquidity_usd")
        drop = (liq / peak - 1) * 100 if liq is not None and peak else None
        return {
            "pool": addr,
            "token": p.get("token"),
            "name": self.names.get(addr) or "",
            "age_min": None if created is None else round((now - created).total_seconds() / 60),
            "peak_liquidity_usd": peak,
            "last_price_usd": p.get("last_price_usd"),
            "liquidity_from_peak_pct": None if drop is None else round(drop, 1),
            "safety_done": p.get("safety_done"),
            "trades_done": p.get("trades_done"),
            **snap,
            **safe,
        }
