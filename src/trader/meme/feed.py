"""Read the recorder's event files in time order (ADR-066, ADR-069).

Days are ``<YYYY-MM-DD>.jsonl`` (the current day) or ``.jsonl.gz`` (finished days). ``Tail``
remembers how far it has read so the live bot only sees new lines; a half-written last line
is left for the next read.
"""

from __future__ import annotations

import gzip
import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any


def day_files(folder: Path, since: str | None = None) -> list[Path]:
    """Every day file in date order, from ``since`` (YYYY-MM-DD) on."""
    files: dict[str, Path] = {}
    for f in folder.glob("*.jsonl*"):
        day = f.name[:10]
        if since is None or day >= since:
            # Reason: during gzip both copies exist for a moment; the plain one is complete.
            if day not in files or f.suffix == ".jsonl":
                files[day] = f
    return [files[d] for d in sorted(files)]


def _lines(path: Path) -> Iterator[str]:
    opener = gzip.open if path.suffix == ".gz" else open
    with opener(path, "rt", encoding="utf-8") as fh:
        yield from fh


def read_events(folder: Path, since: str | None = None) -> Iterator[dict[str, Any]]:
    """Every recorded event from ``since`` on, oldest first; unreadable lines are skipped."""
    for f in day_files(folder, since):
        for line in _lines(f):
            if line.endswith("\n"):
                try:
                    yield json.loads(line)
                except ValueError:
                    continue


class Tail:
    """New events since the last call, across day changes."""

    def __init__(self, folder: Path) -> None:
        """Start at the end of what exists now (call ``catch_up`` first to read history)."""
        self.folder = folder
        self.day: str | None = None
        self.offset = 0

    def catch_up(self, since: str | None) -> Iterator[dict[str, Any]]:
        """Read history from ``since`` and position the tail at its end."""
        files = day_files(self.folder, since)
        for f in files[:-1]:
            for line in _lines(f):
                if line.endswith("\n"):
                    try:
                        yield json.loads(line)
                    except ValueError:
                        continue
        if files:
            self.day, self.offset = files[-1].name[:10], 0
            yield from self.poll()

    def poll(self) -> Iterator[dict[str, Any]]:
        """Complete lines added since the last call (moves to the next day when one starts)."""
        while True:
            files = day_files(self.folder, self.day)
            if not files:
                return
            current = files[0]
            if current.name[:10] != self.day:
                self.day, self.offset = current.name[:10], 0
            if current.suffix == ".jsonl":
                with current.open("rb") as fh:
                    fh.seek(self.offset)
                    data = fh.read()
                end = data.rfind(b"\n") + 1
                self.offset += end
                for line in data[:end].decode("utf-8").splitlines():
                    try:
                        yield json.loads(line)
                    except ValueError:
                        continue
            else:
                # Reason: the day was gzipped since the last read; finish it from the archive.
                pos = 0
                for line in _lines(current):
                    if pos >= self.offset and line.endswith("\n"):
                        try:
                            yield json.loads(line)
                        except ValueError:
                            pass
                    pos += len(line.encode("utf-8"))
            if len(files) == 1:
                return
            self.day, self.offset = files[1].name[:10], 0
