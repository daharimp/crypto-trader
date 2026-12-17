"""Live updates for the dashboard: new account events as they are written (ADR-079).

Read-only. Each open page holds one Server-Sent Events stream (``GET /api/stream``). The
stream watches the accounts' event logs and sends each new line of interest as it appears,
so the page can show a pop-up and refresh at once instead of waiting for its next minute.
"""

from __future__ import annotations

import json
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

# Reason: what the owner wants to hear about at once; the rest waits for the minute refresh.
LIVE_KINDS = frozenset(
    {"OPENED", "TAKE_PROFIT", "CLOSED", "LIQUIDATED", "AI_DECISION", "DAY_HALTED"}
)
_KEEP = (
    "at_utc",
    "event",
    "market",
    "side",
    "entry",
    "exit",
    "mark",
    "pnl_usd",
    "fees_usd",
    "step",
    "reason",
    "action",
    "applied",
    "refused",
    "close_pct",
    "stop_price",
)
# Reason: each stream holds a server thread; a few phones and laptops is the real use, and a
# cap keeps stray tabs from using up the server. Past it the page keeps its minute refresh.
MAX_STREAMS = 6
STREAM_SECONDS = 600  # the browser reconnects by itself when a stream ends
POLL_SECONDS = 2.0
HEARTBEAT_SECONDS = 15.0
MAX_READ = 256_000  # bytes read per file per poll


class LiveFeed:
    """New lines of several event logs, from the moment the feed is made."""

    def __init__(self, logs: dict[str, Path]) -> None:
        """
        Start at the current end of each log, so only events written from now on are sent.

        Args:
            logs (dict[str, Path]): Account name to its ``*-events.jsonl``.
        """
        self.logs = logs
        self.offsets = {name: self._size(p) for name, p in logs.items()}

    @staticmethod
    def _size(p: Path) -> int:
        try:
            return p.stat().st_size
        except OSError:
            return 0

    def poll(self) -> list[dict[str, Any]]:
        """
        Events written since the last poll, oldest first, each with its ``account``.

        A log that shrank (a run archived and restarted) is read again from its start. A line
        still being written is left for the next poll.

        Returns:
            list[dict[str, Any]]: New events of the kinds in ``LIVE_KINDS``.
        """
        out: list[dict[str, Any]] = []
        for name, p in self.logs.items():
            size = self._size(p)
            at = self.offsets.get(name, 0)
            if size < at:
                at = 0
            if size == at:
                continue
            try:
                with p.open("rb") as f:
                    f.seek(at)
                    chunk = f.read(min(size - at, MAX_READ))
            except OSError:
                continue
            end = chunk.rfind(b"\n")
            if end < 0:
                continue
            self.offsets[name] = at + end + 1
            for line in chunk[: end + 1].decode("utf-8", errors="replace").splitlines():
                try:
                    e = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if isinstance(e, dict) and e.get("event") in LIVE_KINDS:
                    out.append({"account": name, **{k: e[k] for k in _KEEP if k in e}})
        return out


class StreamGate:
    """At most ``limit`` streams at once."""

    def __init__(self, limit: int = MAX_STREAMS) -> None:
        """Make a gate that admits ``limit`` streams."""
        self._sem = threading.BoundedSemaphore(limit)

    def enter(self) -> bool:
        """Take a place, or return False when every place is taken."""
        return self._sem.acquire(blocking=False)

    def leave(self) -> None:
        """Give a place back."""
        self._sem.release()


def stream_messages(
    feed: LiveFeed,
    seconds: float = STREAM_SECONDS,
    poll: float = POLL_SECONDS,
    heartbeat: float = HEARTBEAT_SECONDS,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> Iterator[bytes]:
    """
    The bytes of one Server-Sent Events stream: a hello, then events and heartbeats.

    Args:
        feed (LiveFeed): Where new events come from.
        seconds (float): How long the stream lasts before it ends (the page reconnects).
        poll (float): Seconds between looks at the logs.
        heartbeat (float): Seconds of quiet before a comment line keeps proxies open.
        clock (Callable[[], float]): Monotonic clock (injectable for tests).
        sleep (Callable[[float], None]): Sleep (injectable for tests).

    Yields:
        bytes: Stream chunks, each ending in a blank line.
    """
    start = quiet = clock()
    yield b"retry: 5000\nevent: hello\ndata: {}\n\n"
    while clock() - start < seconds:
        sleep(poll)
        events = feed.poll()
        if events:
            quiet = clock()
            yield f"data: {json.dumps({'events': events})}\n\n".encode()
        elif clock() - quiet >= heartbeat:
            quiet = clock()
            yield b": keep-alive\n\n"
