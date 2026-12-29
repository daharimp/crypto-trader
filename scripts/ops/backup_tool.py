"""Pack and check the off-server backup (ADR-104). Standard library only: it runs on the host.

``pack`` reads ``data/archive`` (finished paper runs) and ``data/candles/kraken`` and writes
only what the ops repo does not hold yet into a staging folder. ``verify`` checks every copy in
an ops repo checkout against its manifest and can restore it. Neither changes ``data/``.
"""

from __future__ import annotations

import argparse
import calendar
import gzip
import hashlib
import json
import os
import sys
import tarfile
import time
import zlib
from pathlib import Path, PurePosixPath
from typing import Any

MB = 1_000_000
STAMP = "%Y-%m-%dT%H:%M:%SZ"
RUNS = "backups/manifest.jsonl"
CANDLES = "candles/manifest.json"
# Reason: an allowlist. Only these two folders under data/ are ever read, so data/approvals
# (approval tokens), .env and the raw meme recorder files cannot get in; inside them, only the
# plain result files the bots write are taken, and anything else is reported.
SUFFIXES = {".json", ".jsonl", ".csv", ".md", ".txt"}
SECRET_WORDS = (".env", "approval", "token", "secret", "credential", "password")
CANDLE_DAYS = 6  # Reason: the weekly audit rewrites them; under 7 so a Monday copy is not missed.
MAX_RAW = 1_000 * MB  # Reason: do not spend each hour compressing something that cannot fit.


def sha256(path: Path) -> str:
    """SHA-256 of a file, read in chunks."""
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(MB), b""):
            digest.update(chunk)
    return digest.hexdigest()


def load_cache(path: Path) -> dict[str, list[Any]]:
    """Known hashes, ``{file: [size, mtime_ns, ctime_ns, sha256]}``; damaged means empty."""
    try:
        data = json.loads(path.read_text("utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def write_archive(target: Path, files: list[Path]) -> None:
    """Write a ``.tar.gz`` whose bytes depend only on the file names and contents."""
    with target.open("wb") as raw, gzip.GzipFile("", "wb", fileobj=raw, mtime=0) as gz:
        with tarfile.open(fileobj=gz, mode="w", format=tarfile.PAX_FORMAT) as tar:
            for path in sorted(files):
                # Reason: a fresh TarInfo has fixed mode, owner and time (0).
                info = tarfile.TarInfo(path.name)
                with path.open("rb") as fh:
                    info.size = os.fstat(fh.fileno()).st_size
                    tar.addfile(info, fh)


def allowed(name: str) -> bool:
    """True for a plain result file whose name does not look like a secret."""
    low = name.lower()
    return Path(low).suffix in SUFFIXES and not any(w in low for w in SECRET_WORDS)


def read_runs(text: str) -> list[dict[str, Any]]:
    """The run manifest: one JSON object per line, one line per archive."""
    return [json.loads(line) for line in text.splitlines() if line.strip()]


class Packer:
    """Stages new backup files, within a size budget, and collects problems to alert on."""

    def __init__(self, args: argparse.Namespace) -> None:
        self.data = Path(args.data)
        self.out = Path(args.out)
        self.repo_files = set(Path(args.existing).read_text("utf-8").splitlines())
        self.max_file = int(args.max_file_mb * MB)
        self.budget = int(args.max_push_mb * MB)
        self.max_total = int(args.max_total_mb * MB)
        self.now = time.time()
        self.settled = self.now - args.settle_min * 60
        self.stamp = time.strftime(STAMP, time.gmtime(self.now))
        self.used = 0
        self.problems: list[str] = []
        self.complete = True  # False when this push was full before everything was looked at
        self.cache_path = Path(args.cache) if args.cache else None
        self.cache = load_cache(self.cache_path) if self.cache_path else {}

    def fits(self, size: int) -> bool:
        """Whether a file fits this push; a big one goes alone, so it is never stuck."""
        return self.used == 0 or self.used + size <= self.budget

    def file_hash(self, path: Path, key: str) -> str:
        """SHA-256 of a file, read again only when its size or times changed.

        Reason: the change time (ctime) also moves when an edit keeps the size and the mtime.
        """
        st = path.stat()
        seen = [st.st_size, st.st_mtime_ns, st.st_ctime_ns]
        known = self.cache.get(key)
        if not isinstance(known, list) or known[:-1] != seen:
            known = [*seen, sha256(path)]
            self.cache[key] = known
        return str(known[-1])

    def save_cache(self) -> None:
        """Keep the known hashes for the next hour; losing them only costs one more read."""
        if self.cache_path:
            tmp = self.cache_path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.cache), "utf-8")
            tmp.replace(self.cache_path)

    def unreadable(self, exc: OSError) -> None:
        """Report a folder that cannot be listed (one that does not exist yet is fine)."""
        if not isinstance(exc, FileNotFoundError):
            self.problems.append(f"{exc.filename}: unreadable ({exc.strerror})")

    def runs(self, manifest: Path) -> None:
        """Pack each finished run folder that has no copy yet."""
        old = manifest.read_text("utf-8")
        entries = read_runs(old)
        total = sum(e["bytes"] for e in entries)
        added: list[dict[str, Any]] = []
        root = self.data / "archive"
        # Reason: each folder that holds files is one unit, so a new run never touches the
        # archive of an old one. os.walk does not follow links out of data/archive.
        for folder, dirs, names in os.walk(root, onerror=self.unreadable):
            dirs.sort()
            source = Path(folder).relative_to(root).as_posix()
            entry = self.one_run(Path(folder), source, sorted(names), entries)
            if entry is None:
                continue
            staged = self.out / entry["archive"]
            if total + entry["bytes"] > self.max_total:
                staged.unlink()
                self.problems.append(f"backups/ reached {self.max_total // MB} MB; copying stopped")
                self.complete = False
                break
            if not self.fits(entry["bytes"]):
                staged.unlink()
                self.complete = False
                break  # Reason: the next hourly push goes on from here.
            self.used += entry["bytes"]
            total += entry["bytes"]
            added.append(entry)
        if added:
            lines = "".join(json.dumps(e, sort_keys=True) + "\n" for e in added)
            (self.out / RUNS).write_text(old + lines, "utf-8")

    def one_run(
        self, folder: Path, source: str, names: list[str], entries: list[dict[str, Any]]
    ) -> dict[str, Any] | None:
        """Stage one folder's archive and return its manifest entry, or None if not needed."""
        keep, sizes = [], {}
        for name in names:
            path = folder / name
            if path.is_symlink() or not allowed(name):
                self.problems.append(f"archive/{source}/{name}: not a plain result file, left out")
                continue
            keep.append(path)
        try:
            sizes = {p.name: p.stat().st_size for p in keep}
            newest = max([folder.stat().st_mtime, *(p.stat().st_mtime for p in keep)])
        except OSError as exc:
            self.problems.append(f"archive/{source}: unreadable ({exc.strerror})")
            return None
        if not keep or newest > self.settled:
            return None  # Reason: the bot may still be moving files into this folder.
        copies = [e for e in entries if e["source"] == source]
        try:
            hashes = {p.name: self.file_hash(p, f"{source}/{p.name}") for p in keep}
        except OSError as exc:
            self.problems.append(f"archive/{source}: unreadable ({exc.strerror})")
            return None
        if copies and {f["name"]: f["sha256"] for f in copies[-1]["files"]} == hashes:
            return None
        # Reason: a folder that changed after its copy gets a second archive; the first stays.
        tail = f".r{len(copies) + 1}" if copies else ""
        rel = f"backups/{'loose' if source == '.' else source}{tail}.tar.gz"
        if rel in self.repo_files:
            self.problems.append(f"{rel} exists but the manifest does not list it; not replaced")
            return None
        if sum(sizes.values()) > MAX_RAW:
            self.problems.append(f"archive/{source}: over {MAX_RAW // MB} MB, not copied")
            return None
        target = self.out / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        try:
            write_archive(target, keep)
        except OSError as exc:
            target.unlink(missing_ok=True)
            self.problems.append(f"archive/{source}: unreadable ({exc.strerror})")
            return None
        entry: dict[str, Any] = {
            "source": source,
            "archive": rel,
            "bytes": target.stat().st_size,
            "sha256": sha256(target),
            "at": self.stamp,
            "files": [{"name": n, "bytes": sizes[n], "sha256": h} for n, h in hashes.items()],
        }
        if entry["bytes"] > self.max_file:
            fault = f"{entry['bytes'] / MB:.0f} MB compressed, over the {self.max_file // MB} MB"
            fault += " limit, not copied"
        else:
            fault = check_archive(target, entry, None) or ""
            if fault:  # Reason: a wrong remembered hash must not block this folder for good.
                for p in keep:
                    self.cache.pop(f"{source}/{p.name}", None)
        if fault:
            target.unlink()
            self.problems.append(f"archive/{source}: {fault}")
            return None
        return entry

    def candles(self, manifest: Path) -> None:
        """Stage new candle files, and changed ones at most about once a week."""
        listed: dict[str, Any] = json.loads(manifest.read_text("utf-8") or "{}")
        changed = False
        for path in sorted((self.data / "candles" / "kraken").glob("*.json")):
            old = listed.get(path.name)
            if path.is_symlink() or path.stat().st_mtime > self.settled:
                continue
            if old and self.now - parse_utc(old["at"]) < CANDLE_DAYS * 86400:
                continue
            try:
                raw = path.read_bytes()
                json.loads(raw)
            except (OSError, ValueError) as exc:
                self.problems.append(f"candles {path.name}: unreadable ({type(exc).__name__})")
                continue
            digest = hashlib.sha256(raw).hexdigest()
            if old and old["sha256"] == digest:
                continue
            # Reason: stored as plain JSON (git compresses it and sends only the new rows of a
            # grown file), so the limit is checked on what one full copy takes in git.
            size = len(zlib.compress(raw))
            if max(size, len(raw) // 2) > self.max_file:
                self.problems.append(f"candles {path.name}: over the file limit, not copied")
                continue
            if not self.fits(size):
                self.complete = False
                break
            target = self.out / "candles" / "kraken" / path.name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(raw)
            listed[path.name] = {"bytes": len(raw), "sha256": digest, "at": self.stamp}
            self.used += size
            changed = True
        if changed:
            (self.out / CANDLES).write_text(
                json.dumps(listed, indent=1, sort_keys=True) + "\n", "utf-8"
            )


def parse_utc(text: str) -> float:
    """Epoch seconds of a manifest time stamp."""
    return calendar.timegm(time.strptime(text, STAMP))


def safe_join(root: Path, rel: str) -> Path:
    """Join a manifest path under ``root``; refuse one that would leave it."""
    if PurePosixPath(rel).is_absolute() or ".." in PurePosixPath(rel).parts:
        raise ValueError(f"unsafe path {rel!r}")
    return root / rel


def write_new(path: Path, raw: bytes) -> None:
    """Write a restored file; never over an existing one."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("xb") as fh:
        fh.write(raw)


def check_archive(archive: Path, entry: dict[str, Any], to: Path | None) -> str | None:
    """Unpack one archive in memory and compare it with its manifest entry; None if it matches."""
    try:
        if sha256(archive) != entry["sha256"]:
            return "checksum differs from the manifest"
        want = {f["name"]: f for f in entry["files"]}
        got: dict[str, bytes] = {}
        with tarfile.open(archive, "r:gz") as tar:
            for member in tar:
                fh = tar.extractfile(member)
                got[member.name] = fh.read() if fh else b""
        if set(got) != set(want):
            return "file list differs from the manifest"
        for name, raw in got.items():
            if hashlib.sha256(raw).hexdigest() != want[name]["sha256"]:
                return f"{name} differs from the manifest"
        for name, raw in got.items():
            if to is not None:
                write_new(safe_join(to, name), raw)
    except (OSError, EOFError, ValueError, tarfile.TarError, zlib.error) as exc:
        return f"does not unpack or restore ({type(exc).__name__}: {exc})"
    return None


def pack(args: argparse.Namespace) -> int:
    """Stage what is new; problems go to a file so the caller can alert."""
    packer = Packer(args)
    packer.out.mkdir(parents=True, exist_ok=True)
    packer.candles(Path(args.candle_manifest))
    packer.runs(Path(args.run_manifest))
    Path(args.problems).write_text("".join(p + "\n" for p in packer.problems), "utf-8")
    if packer.complete and args.complete:
        Path(args.complete).touch()
    packer.save_cache()
    return 0


def verify(args: argparse.Namespace) -> int:
    """Check every copy in an ops repo checkout; 0 all match, 1 a mismatch, 2 nothing to check."""
    repo, to = Path(args.repo), Path(args.to) if args.to else None
    runs, candles = repo / RUNS, repo / CANDLES
    results: list[tuple[str, str | None]] = []
    for entry in read_runs(runs.read_text("utf-8")) if runs.exists() else []:
        if args.only in entry["archive"]:
            rel = entry["archive"][len("backups/") : -len(".tar.gz")]
            dest = safe_join(to / "archive", rel) if to else None
            fault = check_archive(safe_join(repo, entry["archive"]), entry, dest)
            results.append((entry["archive"], fault))
    for name, item in json.loads(candles.read_text("utf-8")).items() if candles.exists() else []:
        rel, fault = f"candles/kraken/{name}", None
        if args.only not in rel:
            continue
        try:
            raw = safe_join(repo, rel).read_bytes()
            if hashlib.sha256(raw).hexdigest() != item["sha256"]:
                fault = "checksum differs from the manifest"
            elif to:
                write_new(safe_join(to, rel), raw)
        except (OSError, ValueError) as exc:
            fault = f"{type(exc).__name__}: {exc}"
        results.append((rel, fault))
    for rel, fault in results:
        print(f"BAD {rel}: {fault}" if fault else f"ok  {rel}")
    bad = sum(1 for _, fault in results if fault)
    print(f"{len(results)} checked, {bad} bad")
    return 2 if not results else int(bad > 0)


def main() -> int:
    """Command line entry point."""
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("pack")
    for name in ("data", "out", "existing", "run-manifest", "candle-manifest", "problems"):
        p.add_argument(f"--{name}", required=True)
    p.add_argument("--cache", default="", help="where known file hashes are kept between runs")
    p.add_argument("--complete", default="", help="file created when everything was looked at")
    p.add_argument("--max-file-mb", type=float, default=45)
    p.add_argument("--max-push-mb", type=float, default=20)
    p.add_argument("--max-total-mb", type=float, default=1000)
    p.add_argument("--settle-min", type=float, default=60)
    v = sub.add_parser("verify")
    v.add_argument("repo")
    v.add_argument("--to", default="", help="also restore into this folder (never overwrites)")
    v.add_argument("--only", default="", help="only copies whose path contains this text")
    args = parser.parse_args()
    return pack(args) if args.cmd == "pack" else verify(args)


if __name__ == "__main__":
    sys.exit(main())
