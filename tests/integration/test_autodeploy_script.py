"""ADR-063: ``scripts/ops/autodeploy.sh`` starts the service list of the commit it deploys.

Before the fix it read ``PAPER_SERVICES`` before pulling, so the commit that retired top10 was
started with the old list, failed with "no such service" and rolled back. Runs the real script
on a real local git repository; ``docker`` and ``curl`` are stubs.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
OLD = "PAPER_SERVICES=(paper perps perps-top10 review)"
NEW = "PAPER_SERVICES=(paper perps review)"

pytestmark = pytest.mark.skipif(
    shutil.which("flock") is None or shutil.which("git") is None, reason="needs flock and git"
)


def _git(cwd: Path, *args: str, env: dict[str, str]) -> str:
    out = subprocess.run(["git", *args], cwd=cwd, env=env, capture_output=True, text=True)
    assert out.returncode == 0, out.stderr
    return out.stdout.strip()


class Server:
    """A bot checkout one commit behind origin/main, where that commit retires a service."""

    def __init__(self, tmp: Path) -> None:
        self.state, self.docker_log, self.up_fails = tmp / "state", tmp / "docker.txt", tmp / "f"
        self.commits = tmp / "commits.txt"
        self.state.mkdir()
        bin_dir = tmp / "bin"
        bin_dir.mkdir()
        (bin_dir / "curl").write_text("#!/bin/sh\nexit 0\n")
        # Reason: like real Compose, `up` fails when it names a service the file no longer has.
        (bin_dir / "docker").write_text(
            "#!/bin/sh\n"
            f'echo "$@" >>"{self.docker_log}"\n'
            f'case "$*" in *" build "*) echo "$TRADER_COMMIT" >>"{tmp}/commits.txt";; esac\n'
            'case "$*" in *" up "*)\n'
            f'  if [ -f "{self.up_fails}" ]; then rm "{self.up_fails}"; exit 1; fi\n'
            '  case "$*" in *perps-top10*) grep -q perps-top10 scripts/ops/common.sh || exit 1;;'
            " esac;;\nesac\nexit 0\n"
        )
        for f in bin_dir.iterdir():
            f.chmod(0o755)
        self.env = {
            **os.environ,
            "PATH": f"{bin_dir}:{os.environ['PATH']}",
            "HOME": str(tmp),
            "GIT_AUTHOR_NAME": "t",
            "GIT_AUTHOR_EMAIL": "t@example.invalid",
            "GIT_COMMITTER_NAME": "t",
            "GIT_COMMITTER_EMAIL": "t@example.invalid",
            "OPS_STATE_DIR": str(self.state),
        }
        origin, self.bot, work = tmp / "origin.git", tmp / "bot", tmp / "work"
        _git(tmp, "init", "-q", "--bare", "-b", "main", str(origin), env=self.env)
        _git(tmp, "clone", "-q", str(origin), str(work), env=self.env)
        ops = work / "scripts" / "ops"
        ops.mkdir(parents=True)
        for name in ("common.sh", "autodeploy.sh"):
            shutil.copy(ROOT / "scripts" / "ops" / name, ops / name)
        common = (ops / "common.sh").read_text().splitlines()
        lines = [OLD if line.startswith("PAPER_SERVICES=") else line for line in common]
        (ops / "common.sh").write_text("\n".join(lines) + "\n")
        (work / "src").mkdir()
        (work / "src" / "bot.py").write_text("A = 1\n")
        _git(work, "add", "-A", env=self.env)
        _git(work, "commit", "-qm", "old", env=self.env)
        _git(work, "push", "-q", "origin", "HEAD:main", env=self.env)
        _git(tmp, "clone", "-q", str(origin), str(self.bot), env=self.env)
        self.old_sha = _git(self.bot, "rev-parse", "HEAD", env=self.env)
        (self.state / "deployed-sha").write_text(self.old_sha + "\n")
        (ops / "common.sh").write_text((ops / "common.sh").read_text().replace(OLD, NEW))
        _git(work, "commit", "-qam", "retire top10", env=self.env)
        _git(work, "push", "-q", "origin", "HEAD:main", env=self.env)
        self.new_sha = _git(work, "rev-parse", "HEAD", env=self.env)
        self.env["CRYPTO_TRADER_DIR"] = str(self.bot)

    def run(self) -> subprocess.CompletedProcess[str]:
        script = self.bot / "scripts" / "ops" / "autodeploy.sh"
        return subprocess.run(
            ["bash", str(script)], env=self.env, capture_output=True, text=True, timeout=60
        )

    def push(self, path: str, text: str) -> str:
        """Commit one file to origin/main; returns the short commit."""
        work = self.bot.parent / "work"
        (work / path).write_text(text)
        _git(work, "add", "-A", env=self.env)
        _git(work, "commit", "-qm", path, env=self.env)
        _git(work, "push", "-q", "origin", "HEAD:main", env=self.env)
        return _git(work, "rev-parse", "--short", "HEAD", env=self.env)

    def ups(self) -> list[str]:
        return [c for c in self.docker_log.read_text().splitlines() if " up " in c]


def test_a_deploy_starts_the_pulled_service_list(tmp_path: Path) -> None:
    server = Server(tmp_path)
    r = server.run()
    assert r.returncode == 0, r.stdout + r.stderr
    assert server.ups() == ["compose up -d paper perps review"]
    assert (server.state / "deployed-sha").read_text().strip() == server.new_sha


def test_a_rollback_restarts_the_old_service_list(tmp_path: Path) -> None:
    server = Server(tmp_path)
    server.up_fails.touch()
    r = server.run()
    assert r.returncode == 1
    assert server.ups() == [
        "compose up -d paper perps review",
        "compose up -d paper perps perps-top10 review",
    ]
    assert (server.state / "deployed-sha").read_text().strip() == server.old_sha
    assert (server.state / f"failed-{server.new_sha}").exists()


def test_the_build_gets_the_last_commit_that_changed_the_code(tmp_path: Path) -> None:
    """ADR-105: a deploy that leaves the code alone builds the same image, so no bot restarts."""
    server = Server(tmp_path)
    old = _git(server.bot, "rev-parse", "--short", "HEAD", env=server.env)
    assert server.run().returncode == 0  # the new commit only changed scripts/ops
    new = server.push("src/bot.py", "A = 2\n")
    assert server.run().returncode == 0
    assert server.commits.read_text().split() == [old, new]
