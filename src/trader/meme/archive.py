"""Archive a retired meme paper run and prove the copy (ADR-103).

The run's files are copied, not moved: the dashboard keeps showing the final account, and a
failed archive never loses anything. Each copy is read back and compared before it counts, and
``archive.json`` next to the copies records their sizes, checksums and the final totals.
"""

from __future__ import annotations

import hashlib
import json
import os
from datetime import datetime
from pathlib import Path
from typing import Any

MANIFEST = "archive.json"


class ArchiveError(RuntimeError):
    """The run could not be archived completely."""


def _copy(src: Path, dest: Path) -> dict[str, Any]:
    """Copy ``src`` over ``dest`` in one step and check what landed on disk."""
    # Reason: the bot may still be appending, so the copy is compared with the bytes read here,
    # not with the file as it is a moment later.
    data = src.read_bytes()
    tmp = dest.with_name(dest.name + ".tmp")
    with tmp.open("wb") as fh:
        fh.write(data)
        fh.flush()
        os.fsync(fh.fileno())
    if tmp.read_bytes() != data:
        tmp.unlink(missing_ok=True)
        raise ArchiveError(f"the copy of {src.name} does not match the original")
    tmp.replace(dest)
    return {"bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}


def archive_copy(
    state: Path, summary: Path, journal: Path, ledger: Path, folder: Path, now: datetime
) -> tuple[Path, dict[str, Any]]:
    """
    Copy one run into ``folder/<run start>-v<version>/`` and write its manifest.

    Safe to repeat: a later call refreshes the same copies.

    Args:
        state (Path): The run's state file.
        summary (Path): Its summary file.
        journal (Path): Its event journal.
        ledger (Path): Its saved AI answers; the only file that may be missing.
        folder (Path): The account's archive folder.
        now (datetime): Archive time.

    Returns:
        tuple[Path, dict[str, Any]]: The archive folder and the manifest.

    Raises:
        ArchiveError: If a needed file is missing or unreadable, or a copy does not match.
    """
    try:
        run = json.loads(state.read_text(encoding="utf-8"))
        totals = json.loads(summary.read_text(encoding="utf-8"))
        start = str(run["run_start"])
        stamp = start[:19].replace(":", "").replace("-", "")
        dest = folder / f"{stamp}-v{run.get('version')}"
        dest.mkdir(parents=True, exist_ok=True)
        sources = [summary, journal, state, *([ledger] if ledger.exists() else [])]
        files = {src.name: _copy(src, dest / src.name) for src in sources}
        manifest = {
            "run_start": start,
            "version": run.get("version"),
            "archived_utc": now.isoformat(),
            "equity_usd": totals.get("equity_usd"),
            "closed_trades": totals.get("closed_trades"),
            "open_positions": len(totals.get("open") or []),
            "files": files,
        }
        (dest / MANIFEST).write_text(json.dumps(manifest, indent=1), encoding="utf-8")
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise ArchiveError(f"{type(exc).__name__}: {exc}") from exc
    return dest, manifest
