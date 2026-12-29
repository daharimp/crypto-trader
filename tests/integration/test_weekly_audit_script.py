"""ADR-074: ``scripts/ops/weekly_audit.sh`` runs the audit about once a week, on its own lock.

Runs the real script with ``docker``, ``curl`` and ``date`` replaced by stubs, so no network
or containers are needed. The docker stub writes a report the way the audit would.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "ops" / "weekly_audit.sh"

pytestmark = pytest.mark.skipif(shutil.which("flock") is None, reason="needs flock (Linux)")


class Server:
    """A fake server: the audit folder, the docker calls, and the day of the week."""

    def __init__(self, tmp: Path) -> None:
        self.bot = tmp / "bot"
        self.state = tmp / "state"
        self.audit = self.bot / "data" / "reports" / "audit"
        self.alerts_file = tmp / "alerts.txt"
        self.docker_file = tmp / "docker.txt"
        self.fails = tmp / "fails"
        self.board_fails = tmp / "board-fails"
        self.dow = tmp / "dow"
        self.audit.mkdir(parents=True)
        self.state.mkdir()
        (self.bot / ".env").write_text("ALERT_WEBHOOK_URL=https://example.invalid/topic\n")
        self.dow.write_text("2\n")  # Tuesday
        bin_dir = tmp / "bin"
        bin_dir.mkdir()
        (bin_dir / "curl").write_text(
            '#!/bin/sh\ncase "$*" in *" -d "*) echo "$@" >>"' + str(self.alerts_file) + '";; esac\n'
        )
        (bin_dir / "docker").write_text(
            "#!/bin/sh\n"
            'echo "$@" >>"' + str(self.docker_file) + '"\n'
            'case "$*" in *" scoreboard")\n'
            '  [ -f "' + str(self.board_fails) + '" ] && exit 1\n'
            '  touch "' + str(self.audit) + '/scoreboard.json"; exit 0;;\nesac\n'
            '[ -f "' + str(self.fails) + '" ] && exit 1\n'
            'touch "' + str(self.audit) + '/weekly-new.md"\n'
        )
        real_date = shutil.which("date")
        (bin_dir / "date").write_text(
            "#!/bin/sh\n"
            'if [ "$*" = "-u +%u" ]; then cat "' + str(self.dow) + '"; exit 0; fi\n'
            f'exec {real_date} "$@"\n'
        )
        for f in bin_dir.iterdir():
            f.chmod(0o755)
        self.env = {
            **os.environ,
            "PATH": f"{bin_dir}:{os.environ['PATH']}",
            "HOME": str(tmp),
            "CRYPTO_TRADER_DIR": str(self.bot),
            "OPS_STATE_DIR": str(self.state),
        }

    def run(self) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["bash", str(SCRIPT)], env=self.env, capture_output=True, text=True, timeout=60
        )

    def _calls(self) -> list[str]:
        return self.docker_file.read_text().splitlines() if self.docker_file.exists() else []

    def runs(self) -> list[str]:
        return [c for c in self._calls() if not c.endswith("audit scoreboard")]

    def boards(self) -> int:
        """How often the daily scoreboard (ADR-105) was started."""
        return self._calls().count("compose run --rm -T cli audit scoreboard")

    def alerts(self) -> list[str]:
        return self.alerts_file.read_text().splitlines() if self.alerts_file.exists() else []

    def report(self, days_old: float) -> None:
        p = self.audit / "weekly-old.md"
        p.touch()
        t = time.time() - days_old * 86400
        os.utime(p, (t, t))


@pytest.fixture
def server(tmp_path: Path) -> Server:
    return Server(tmp_path)


def test_the_first_audit_runs_at_once_then_waits_a_week(server: Server) -> None:
    assert server.run().returncode == 0
    assert server.runs() == ["compose run --rm -T cli audit weekly"]  # the cli container only
    assert server.run().returncode == 0
    assert len(server.runs()) == 1  # a fresh report: nothing to do


def test_mondays_run_once_the_last_report_is_five_days_old(server: Server) -> None:
    server.report(days_old=6)
    assert server.run().returncode == 0
    assert server.runs() == []  # Tuesday, 6 days: wait for Monday
    server.dow.write_text("1\n")
    assert server.run().returncode == 0
    assert len(server.runs()) == 1


def test_a_missed_monday_runs_on_any_day_after_eight_days(server: Server) -> None:
    server.report(days_old=8.5)
    assert server.run().returncode == 0
    assert len(server.runs()) == 1


def test_a_deploy_hold_postpones_it(server: Server) -> None:
    (server.state / "deploy-hold").write_text("resetting\n")
    assert server.run().returncode == 0
    assert server.runs() == []


def test_a_failure_alerts_once_a_day_and_never_takes_the_shared_lock(server: Server) -> None:
    server.fails.touch()
    assert [server.run().returncode for _ in range(2)] == [1, 1]
    assert len(server.alerts()) == 1 and "weekly strategy audit failed" in server.alerts()[0]
    assert not (server.state / "ops.lock").exists()
    server.fails.unlink()
    assert server.run().returncode == 0
    assert not (server.state / "audit-failed").exists()


def _age(path: Path, hours: float) -> None:
    t = time.time() - hours * 3600
    os.utime(path, (t, t))


def test_the_scoreboard_runs_once_a_day_whether_or_not_the_audit_is_due(server: Server) -> None:
    server.report(days_old=1)
    for _ in range(2):
        assert server.run().returncode == 0
    assert (server.boards(), server.runs()) == (1, [])
    _age(server.audit / "scoreboard.json", 24)
    server.run()
    assert server.boards() == 2


def test_a_deploy_hold_postpones_the_scoreboard(server: Server) -> None:
    (server.state / "deploy-hold").write_text("resetting\n")
    server.run()
    assert server.boards() == 0


def test_a_failed_scoreboard_never_stops_the_audit(server: Server) -> None:
    server.board_fails.touch()
    for _ in range(2):
        assert server.run().returncode == 0
    assert (server.boards(), len(server.runs()), len(server.alerts())) == (1, 1, 1)
    assert "AI scoreboard failed" in server.alerts()[0]
    _age(server.state / "scoreboard-failed", 7)
    server.board_fails.unlink()
    server.run()
    assert server.boards() == 2 and not (server.state / "scoreboard-failed").exists()
