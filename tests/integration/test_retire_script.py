"""ADR-103: ``scripts/ops/retire.sh`` archives a retired bot's run, then removes its container.

Runs the real script with ``docker``, ``git`` and ``curl`` replaced by stubs.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "ops" / "retire.sh"
SHA = "0123456789abcdef0123456789abcdef01234567"

pytestmark = pytest.mark.skipif(shutil.which("flock") is None, reason="needs flock (Linux)")

ARCHIVE = "compose run --rm -T cli meme moonbot archive --account 500"


class Server:
    """A fake server with one moonbot-500 container."""

    def __init__(self, tmp: Path) -> None:
        self.tmp = tmp
        self.bot = tmp / "bot"
        self.state = tmp / "state"
        self.container = tmp / "container"
        self.calls = tmp / "docker.txt"
        self.alerts_file = tmp / "alerts.txt"
        for d in (self.bot, self.state, tmp / "bin"):
            d.mkdir()
        self.container.touch()
        self.deploy(SHA)
        (self.bot / ".env").write_text("ALERT_WEBHOOK_URL=https://example.invalid/topic\n")
        stubs = {
            "curl": f'echo "$@" >>"{self.alerts_file}"',
            "git": f"echo {SHA}",
            # fail-archive / fail-stopped-archive: the archive fails always / once stopped.
            "docker": f"""echo "$@" >>"{self.calls}"
case "$*" in
  "ps -q "*) [ -f "{tmp}/fail-ps-running" ] && exit 1
    [ -f "{self.container}" ] && [ ! -f "{tmp}/stopped" ] && echo c1 ;;
  "ps -aq "*service=moonbot-500*) [ -f "{self.container}" ] && echo c1 ;;
  "compose run "*)
    [ -f "{tmp}/fail-archive" ] && echo "NOT archived" && exit 3
    [ -f "{tmp}/fail-stopped-archive" ] && [ -f "{tmp}/stopped" ] && exit 3
    echo "moonbot-500 archived to /app/data/archive/x: 4 files checked" ;;
  "stop "*) touch "{tmp}/stopped" ;;
  "rm "*) rm "{self.container}" ;;
esac
exit 0""",
        }
        for name, body in stubs.items():
            path = tmp / "bin" / name
            path.write_text(f"#!/bin/sh\n{body}\n")
            path.chmod(0o755)

    def deploy(self, sha: str) -> None:
        (self.state / "deployed-sha").write_text(sha + "\n")

    def run(self, script: Path = SCRIPT) -> list[str]:
        """Run the script; return what it asked docker to do, without the lookups."""
        self.calls.write_text("")
        env = {
            **os.environ,
            "PATH": f"{self.tmp / 'bin'}:{os.environ['PATH']}",
            "HOME": str(self.tmp),
            "CRYPTO_TRADER_DIR": str(self.bot),
            "OPS_STATE_DIR": str(self.state),
        }
        r = subprocess.run(
            ["bash", str(script)], env=env, capture_output=True, text=True, timeout=60
        )
        assert r.returncode == 0, r.stdout + r.stderr
        return [c for c in self.calls.read_text().splitlines() if not c.startswith("ps ")]

    def alerts(self) -> list[str]:
        return self.alerts_file.read_text().splitlines() if self.alerts_file.exists() else []


@pytest.fixture
def server(tmp_path: Path) -> Server:
    return Server(tmp_path)


def test_it_archives_before_the_stop_and_again_before_the_removal(server: Server) -> None:
    assert server.run() == [ARCHIVE, "stop -t 60 c1", ARCHIVE, "rm c1"]
    assert "archived to" in (server.bot / "data/ops/retired.txt").read_text()
    assert len(server.alerts()) == 1 and "moonbot-500 is retired" in server.alerts()[0]
    assert server.run() == [] and len(server.alerts()) == 1  # done: nothing more, ever


def test_a_failed_archive_never_stops_the_bot(server: Server) -> None:
    (server.tmp / "fail-archive").touch()
    assert server.run() == [ARCHIVE] == server.run()
    assert len(server.alerts()) == 1 and "not archived" in server.alerts()[0]
    (server.tmp / "fail-archive").unlink()
    assert server.run()[-1] == "rm c1"


def test_a_failed_final_archive_keeps_the_stopped_container(server: Server) -> None:
    (server.tmp / "fail-stopped-archive").touch()
    assert server.run() == [ARCHIVE, "stop -t 60 c1", ARCHIVE]
    assert server.container.exists() and "final archive failed" in server.alerts()[0]
    (server.tmp / "fail-stopped-archive").unlink()
    assert server.run()[-1] == "rm c1"


def _age_marker(server: Server, hours: float) -> None:
    marker = server.state / "retire-failed-moonbot-500"
    then = time.time() - hours * 3600
    os.utime(marker, (then, then))


def test_a_lasting_final_archive_failure_never_says_the_bot_still_runs(server: Server) -> None:
    (server.tmp / "fail-stopped-archive").touch()
    server.run()
    for _ in range(3):  # the next runs, 15 minutes apart: the same problem, no new alert
        assert server.run() == [ARCHIVE]
    assert len(server.alerts()) == 1
    _age_marker(server, 7)
    server.run()
    assert len(server.alerts()) == 2  # the 6-hour reminder tells the same truth
    for alert in server.alerts():
        assert "it is stopped" in alert and "still running" not in alert


def test_a_new_phase_alerts_at_once(server: Server) -> None:
    (server.tmp / "fail-archive").touch()
    server.run()
    assert "still running" in server.alerts()[0]
    (server.tmp / "fail-archive").unlink()
    (server.tmp / "fail-stopped-archive").touch()
    server.run()  # within 6 hours of the first alert, but now the bot is stopped
    assert len(server.alerts()) == 2 and "it is stopped" in server.alerts()[1]


def test_an_unknown_container_state_is_not_guessed(server: Server) -> None:
    (server.tmp / "fail-archive").touch()
    (server.tmp / "fail-ps-running").touch()
    assert server.run() == [ARCHIVE]
    assert "could not be checked" in server.alerts()[0]
    assert "stopped" not in server.alerts()[0] and "still running" not in server.alerts()[0]


def test_it_waits_for_the_deploy_and_never_stops_a_listed_service(server: Server) -> None:
    server.deploy("f" * 40)  # pulled but not built yet: the image has no archive command
    assert server.run() == []
    server.deploy(SHA)
    scripts = server.tmp / "scripts"
    scripts.mkdir()
    shutil.copy(SCRIPT, scripts)
    common = (SCRIPT.parent / "common.sh").read_text()
    (scripts / "common.sh").write_text(common.replace("(perps ", "(perps moonbot-500 "))
    assert server.run(scripts / "retire.sh") == []


def test_the_watchdog_runs_it_before_the_health_check() -> None:
    text = (SCRIPT.parent / "watchdog.sh").read_text()
    assert text.index("start_new.sh") < text.index("retire.sh") < text.index("cli ops health")
    assert os.access(SCRIPT, os.X_OK)
