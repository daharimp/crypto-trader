"""ADR-104: finished runs and candles reach the ops repo once, and can be restored.

Runs the real ``push_status.sh`` (which starts ``backup_data.sh``) against local git repos.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import time
from pathlib import Path

import pytest

from tests.integration.test_push_status_script import ROOT, Server, _git

RESTORE = ROOT / "scripts" / "ops" / "restore_check.sh"
RUN = "perps/perps-paper/20261101T000000__20261115T000000"
OLD = time.time() - 30 * 86400

pytestmark = pytest.mark.skipif(
    shutil.which("git") is None or shutil.which("flock") is None,
    reason="needs git and flock (Linux)",
)


@pytest.fixture
def server(tmp_path: Path) -> Server:
    s = Server(tmp_path)
    s.snapshot(1)
    return s


def put(server: Server, rel: str, data: bytes | str, when: float = OLD) -> Path:
    """Write a file under the server's data folder, last changed at ``when``."""
    path = server.bot / "data" / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data if isinstance(data, bytes) else data.encode())
    os.utime(path, (when, when))
    os.utime(path.parent, (when, when))
    return path


def files(server: Server) -> list[str]:
    out = _git(server.tmp, "--git-dir", str(server.remote), "ls-tree", "-r", "--name-only", "main")
    return [f for f in out.splitlines() if f.startswith(("backups/", "candles/"))]


def backups(server: Server) -> int:
    """How many backup commits were pushed."""
    log = _git(server.tmp, "--git-dir", str(server.remote), "log", "--format=%s", "main")
    return sum(line.startswith("backup ") for line in log.splitlines())


def push(server: Server, value: int, args: str = "") -> None:
    """One hourly push; the status must always arrive, whatever the backup does."""
    server.snapshot(value)
    server.env["BACKUP_ARGS"] = args
    r = server.run()
    assert r.returncode == 0, r.stdout + r.stderr
    assert server.remote_file("health.json") == f'{{"v": {value}}}'


def restore(server: Server, *args: str) -> subprocess.CompletedProcess[str]:
    fresh = server.tmp / f"fresh-{time.time_ns()}"
    _git(server.tmp, "clone", "-q", str(server.remote), str(fresh))
    return check(fresh, *args)


def check(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["bash", str(RESTORE), str(repo), *args], capture_output=True, text=True)


def test_each_run_is_copied_once_and_restores(server: Server) -> None:
    state = put(server, f"archive/{RUN}/state.json", '{"a": 1}')
    put(server, f"archive/{RUN}/events.jsonl", '{"e": 1}\n' * 500)
    put(server, "archive/moonbot-500/20261215T000000-v3/moonbot-500.json", "{}")
    put(server, "archive/follow/20261220T000000-v2/follow-events.jsonl", "{}\n")
    put(server, "candles/kraken/BTC-1h.json", "[[1, 2, 3, 4, 5, 6]]")

    push(server, 1)
    first = files(server)
    push(server, 2)

    assert (
        first
        == files(server)
        == [
            "backups/follow/20261220T000000-v2.tar.gz",
            "backups/manifest.jsonl",
            "backups/moonbot-500/20261215T000000-v3.tar.gz",
            f"backups/{RUN}.tar.gz",
            "candles/kraken/BTC-1h.json",
            "candles/manifest.json",
        ]
    )
    assert backups(server) == 1 and server.alerts() == []

    to = server.tmp / "restored"
    r = restore(server, "--to", str(to))
    assert r.returncode == 0 and "4 checked, 0 bad" in r.stdout, r.stdout + r.stderr
    assert (to / "archive" / RUN / "state.json").read_bytes() == state.read_bytes()
    assert (to / "candles/kraken/BTC-1h.json").read_text() == "[[1, 2, 3, 4, 5, 6]]"
    assert restore(server, "--to", str(to)).returncode == 1  # never overwrites


def test_secrets_and_recorder_data_stay_on_the_server(server: Server) -> None:
    put(server, "approvals/token.json", '{"token": "s3cret"}')
    put(server, "meme/recorder/2026-12-01.jsonl", "s3cret\n")
    put(server, f"archive/{RUN}/state.json", "{}")
    put(server, f"archive/{RUN}/.env", "KEY=s3cret")
    (server.bot / "data/archive" / RUN / "link.json").symlink_to(server.bot / ".env")
    os.utime(server.bot / "data/archive" / RUN, (OLD, OLD))

    push(server, 1)

    assert files(server) == ["backups/manifest.jsonl", f"backups/{RUN}.tar.gz"]
    listed = json.loads(server.remote_file("backups/manifest.jsonl"))
    assert [f["name"] for f in listed["files"]] == ["state.json"]
    assert len(server.alerts()) == 1 and "link.json" in "".join(server.calls.read_text())


def test_push_cap_spreads_a_first_sync_and_big_files_alert_once(server: Server) -> None:
    for i in range(3):
        put(server, f"archive/follow/run{i}/a.json", os.urandom(60_000))
    put(server, "archive/moonbot/big/a.json", os.urandom(200_000))
    args = "--max-push-mb 0.1 --max-file-mb 0.15"

    counts = []
    for i in range(1, 5):
        push(server, i, args)
        counts.append(len([f for f in files(server) if f.endswith(".gz")]))

    assert counts == [1, 2, 3, 3]
    assert "backups/moonbot/big.tar.gz" not in files(server)
    assert len([a for a in server.alerts() if "archive/moonbot/big" in a]) == 1
    assert restore(server).returncode == 0


def test_total_size_limit_stops_copying_and_alerts(server: Server) -> None:
    for i in range(2):
        put(server, f"archive/follow/run{i}/a.json", os.urandom(60_000))
    push(server, 1, "--max-total-mb 0.1")
    assert "backups/follow/run0.tar.gz" in files(server)
    assert "backups/follow/run1.tar.gz" not in files(server)
    assert "copying stopped" in server.alerts()[0]


def test_unfinished_run_waits_and_a_changed_one_gets_a_second_copy(server: Server) -> None:
    put(server, f"archive/{RUN}/state.json", "{}", time.time())
    push(server, 1)
    assert files(server) == []

    put(server, f"archive/{RUN}/state.json", "{}")
    push(server, 2)
    one = server.remote_file("backups/manifest.jsonl")
    put(server, f"archive/{RUN}/late.json", "{}")
    push(server, 3)

    assert f"backups/{RUN}.r2.tar.gz" in files(server)
    assert server.remote_file("backups/manifest.jsonl").startswith(one)
    shutil.rmtree(server.bot / "data" / "archive")
    shutil.rmtree(server.clone / "backups")
    push(server, 4)
    assert f"backups/{RUN}.tar.gz" in files(server)  # deleting locally deletes no copy
    assert restore(server).returncode == 0


def test_candles_are_copied_about_weekly(server: Server) -> None:
    put(server, "candles/kraken/BTC-1h.json", "[1]")
    push(server, 1)
    put(server, "candles/kraken/BTC-1h.json", "[1, 2]")
    push(server, 2)
    assert server.remote_file("candles/kraken/BTC-1h.json") == "[1]"

    manifest = json.loads(server.remote_file("candles/manifest.json"))
    manifest["BTC-1h.json"]["at"] = "2026-01-01T00:00:00Z"
    server.upstream_commit("candles/manifest.json", json.dumps(manifest))
    put(server, "candles/kraken/ETH-1h.json", "[1, ")  # cut off mid-write
    push(server, 3)
    assert server.remote_file("candles/kraken/BTC-1h.json") == "[1, 2]"
    assert "candles/kraken/ETH-1h.json" not in files(server)
    assert restore(server).returncode == 0


def test_failed_backup_push_never_stops_the_status(server: Server) -> None:
    put(server, f"archive/{RUN}/state.json", "{}")
    hook = server.remote / "hooks" / "pre-receive"
    hook.write_text(
        "#!/bin/sh\nread old new ref\n"
        'case "$(git log -1 --format=%s "$new")" in backup*) exit 1;; esac\n'
    )
    hook.chmod(0o755)

    push(server, 1)
    push(server, 2)
    assert files(server) == []
    assert len(server.alerts()) == 1 and "off-server backup" in server.alerts()[0]

    hook.unlink()
    push(server, 3)
    assert f"backups/{RUN}.tar.gz" in files(server)
    assert "fine again" in server.alerts()[-1]


def test_restore_check_catches_damage(server: Server) -> None:
    put(server, f"archive/{RUN}/state.json", "{}")
    put(server, "candles/kraken/BTC-1h.json", "[1]")
    push(server, 1)
    repo = server.tmp / "copy"
    _git(server.tmp, "clone", "-q", str(server.remote), str(repo))
    assert check(repo).returncode == 0

    archive = repo / "backups" / f"{RUN}.tar.gz"
    archive.write_bytes(archive.read_bytes()[:-20])
    (repo / "candles/kraken/BTC-1h.json").unlink()
    r = check(repo)
    assert r.returncode == 1 and "2 checked, 2 bad" in r.stdout
    assert check(server.tmp / "bot").returncode == 2  # nothing to check is not a pass
