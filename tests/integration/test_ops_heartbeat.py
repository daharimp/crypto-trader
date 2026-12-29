"""ADR-104: the outside heartbeat workflow notices a silent server, without daily spam.

Runs the exact Python step inside ``docs/operations/ops-repo-heartbeat.yml`` against a small
local stand-in for the GitHub API.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any

import pytest
import yaml

WORKFLOW = Path(__file__).resolve().parents[2] / "docs" / "operations" / "ops-repo-heartbeat.yml"


def _ago(hours: float) -> str:
    return (datetime.now(UTC) - timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%SZ")


class GitHub:
    """Answers the three API calls the check makes."""

    def __init__(self) -> None:
        self.commits: list[dict[str, Any]] = []
        self.health: Any = {"generated_utc": _ago(0.5)}
        self.failures: list[float] = []
        self.down = False
        gh = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                body: Any = None
                if self.path.startswith("/repos/o/ops/commits"):
                    body = gh.commits
                elif self.path == "/repos/o/ops/contents/health.json":
                    body = gh.health
                elif self.path.startswith("/repos/o/ops/actions/workflows/hb.yml/runs?"):
                    assert "status=failure" in self.path
                    body = {"workflow_runs": [{"created_at": _ago(h)} for h in gh.failures]}
                self.send_response(500 if gh.down else 404 if body is None else 200)
                self.end_headers()
                self.wfile.write(json.dumps(body).encode())

            def log_message(self, *args: Any) -> None:
                pass

        self.http = HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.http.serve_forever, daemon=True).start()

    def commit(self, hours: float, message: str = "status x", email: str = "ops@localhost") -> None:
        self.commits.append(
            {
                "commit": {
                    "message": message,
                    "author": {"email": email},
                    "committer": {"date": _ago(hours)},
                }
            }
        )

    def check(self) -> subprocess.CompletedProcess[str]:
        steps = yaml.safe_load(WORKFLOW.read_text())["jobs"]["heartbeat"]["steps"]
        env = {
            **os.environ,
            "GITHUB_API_URL": f"http://127.0.0.1:{self.http.server_port}",
            "GITHUB_REPOSITORY": "o/ops",
            "GITHUB_WORKFLOW_REF": "o/ops/.github/workflows/hb.yml@refs/heads/main",
            "GH_TOKEN": "t",
            "RETRY_DELAY": "0",
            "no_proxy": "127.0.0.1",
        }
        return subprocess.run(
            [sys.executable, "-c", steps[0]["run"]],
            env=env,
            capture_output=True,
            text=True,
            timeout=60,
        )


@pytest.fixture
def github() -> Iterator[GitHub]:
    gh = GitHub()
    yield gh
    gh.http.shutdown()


def test_reporting_server_passes(github: GitHub) -> None:
    github.commit(0.1, "intel 2026-12-29", "noreply@anthropic.com")
    github.commit(1)
    r = github.check()
    assert r.returncode == 0 and "reporting" in r.stdout, r.stdout + r.stderr


def test_silent_server_fails_even_when_other_jobs_commit(github: GitHub) -> None:
    github.commit(0.1, "intel 2026-12-29", "noreply@anthropic.com")
    github.commit(3.5)
    github.health = {"generated_utc": _ago(3.6)}
    r = github.check()
    assert r.returncode == 1 and "::error::The server is silent" in r.stdout


def test_stopped_health_check_fails_while_pushes_go_on(github: GitHub) -> None:
    github.commit(0.5)
    github.health = {"generated_utc": _ago(4)}
    r = github.check()
    assert r.returncode == 1 and "health.json over 3 hours" in r.stdout


@pytest.mark.parametrize(
    ("silent_h", "failures", "code"),
    [
        (6, [2.0], 0),  # already emailed about this outage
        (30, [25.0], 1),  # a day later: remind
        (30, [25.0, 1.0], 0),  # reminded an hour ago
        (4, [10.0], 1),  # that failure was an earlier outage, since recovered
        (4, [2.0], 1),  # a failed run before this outage passed the limit was something else
    ],
)
def test_one_alert_per_outage_then_daily(
    github: GitHub, silent_h: float, failures: list[float], code: int
) -> None:
    github.commit(silent_h)
    github.health = {"generated_utc": _ago(silent_h)}
    github.failures = failures
    r = github.check()
    assert r.returncode == code, r.stdout + r.stderr


def test_second_signal_going_stale_alerts_on_its_own(github: GitHub) -> None:
    # health.json has been old for a day and was reminded about; then the pushes stop too.
    github.health = {"generated_utc": _ago(24)}
    github.commit(3.5)
    github.failures = [4.0]
    r = github.check()
    assert r.returncode == 1 and "status commit" in r.stdout.split("::error::")[-1]

    github.failures = [4.0, 0.2]  # that alert is out: quiet again
    assert github.check().returncode == 0


def test_missing_data_and_api_errors_fail(github: GitHub) -> None:
    github.health = {"other": 1}
    r = github.check()  # no status commit at all, unreadable health.json
    assert r.returncode == 1 and "status commit and health.json" in r.stdout

    github.failures = [5.0]
    assert github.check().returncode == 0  # still one a day

    github.down = True
    assert github.check().returncode == 1


def test_workflow_is_read_only() -> None:
    raw = WORKFLOW.read_text()
    flow = yaml.safe_load(raw)
    assert flow["permissions"] == {"contents": "read", "actions": "read"}
    assert "secrets." not in raw and "uses:" not in raw
