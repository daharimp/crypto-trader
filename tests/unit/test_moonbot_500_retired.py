"""ADR-103 (UD-50): Moonbot-500 is retired with a checked archive; Moonbot v5 keeps its books."""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

from tests.conftest import SHIPPED_CONFIGS
from trader.cli import ops
from trader.cli.main import app
from trader.ops.health import EXPECTED_SERVICES

from .test_moonbot import _bot, _launch, _resolved, _run, _snap

ARCHIVE = ["meme", "moonbot", "archive", "--account", "500"]


def _run_files(root: Path, ledger: bool = True) -> dict[str, bytes]:
    """A finished $500 run on disk, as the server holds it; returns each file's bytes."""
    summary = {"equity_usd": 61.93, "closed_trades": 57, "open": [{"pool": "A"}, {"pool": "B"}]}
    files = {
        "state/moonbot-500.json": {"run_start": "2026-12-15T04:16:52.2+00:00", "version": 1},
        "state/moonbot-500-summary.json": summary,
        "logs/moonbot-500-events.jsonl": {"type": "OPENED"},
        **({"state/moonbot-500-ai.jsonl": {"kind": "entry"}} if ledger else {}),
    }
    out = {}
    for name, row in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(row) + "\n")
        out[path.name] = path.read_bytes()
    return out


@pytest.mark.parametrize("ledger", [True, False])
def test_archive_copies_every_file_and_leaves_the_history_readable(
    _isolated_data: Path, ledger: bool
) -> None:
    files = _run_files(_isolated_data, ledger)
    r = CliRunner().invoke(app, ARCHIVE)
    assert r.exit_code == 0, r.output
    dest = _isolated_data / "archive" / "moonbot-500" / "20261215T041652-v1"
    manifest = json.loads((dest / "archive.json").read_text())
    assert set(manifest["files"]) == set(files)
    for name, data in files.items():
        assert (dest / name).read_bytes() == data
        assert manifest["files"][name]["sha256"] == hashlib.sha256(data).hexdigest()
    assert (manifest["equity_usd"], manifest["open_positions"]) == (61.93, 2)
    # Reason: the dashboard and `moonbot status` read the live files, so they must stay.
    left = {
        p.name: p.read_bytes() for d in ("state", "logs") for p in (_isolated_data / d).iterdir()
    }
    assert left == files


def test_archiving_again_refreshes_the_copies(_isolated_data: Path) -> None:
    _run_files(_isolated_data)
    assert CliRunner().invoke(app, ARCHIVE).exit_code == 0
    journal = _isolated_data / "logs" / "moonbot-500-events.jsonl"
    with journal.open("a") as fh:
        fh.write('{"type":"CLOSED"}\n')
    assert CliRunner().invoke(app, ARCHIVE).exit_code == 0
    folders = list((_isolated_data / "archive" / "moonbot-500").iterdir())
    assert len(folders) == 1
    assert (folders[0] / journal.name).read_bytes() == journal.read_bytes()


@pytest.mark.parametrize("missing", ["state/moonbot-500.json", "logs/moonbot-500-events.jsonl"])
def test_an_incomplete_run_is_not_called_archived(_isolated_data: Path, missing: str) -> None:
    _run_files(_isolated_data)
    (_isolated_data / missing).unlink()
    r = CliRunner().invoke(app, ARCHIVE)
    assert r.exit_code == 3 and "NOT archived" in r.output
    assert not list(_isolated_data.rglob("archive.json"))


def test_the_retired_account_cannot_run_and_a_running_one_cannot_be_archived(
    _isolated_data: Path,
) -> None:
    files = _run_files(_isolated_data)
    r = CliRunner().invoke(app, ["meme", "moonbot", "run", "--account", "500", "--polls", "1"])
    assert r.exit_code == 3 and "retired" in r.output
    state = _isolated_data / "state" / "moonbot-500.json"
    assert state.read_bytes() == files[state.name]
    assert CliRunner().invoke(app, ["meme", "moonbot", "archive"]).exit_code == 3


def test_moonbot_500_is_gone_from_the_services_and_the_checks(
    _isolated_data: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = SHIPPED_CONFIGS.parent
    assert "moonbot-500" not in EXPECTED_SERVICES
    assert (
        "moonbot-500" not in yaml.safe_load((root / "docker-compose.yml").read_text())["services"]
    )
    assert "moonbot-500" not in (root / "scripts/ops/common.sh").read_text()
    monkeypatch.setenv("TRADER_CONFIGS_DIR", str(SHIPPED_CONFIGS))
    _run_files(_isolated_data)  # its last files are there, weeks old
    problems, watch = ops.run_watchers([], None, datetime.now(UTC) + timedelta(days=30))
    assert not [p.key for p in problems if "moonbot-500" in p.key]
    assert "moonbot-500" not in [r["bot"] for r in watch["runs"]]


def test_v5_skips_a_pool_under_300k(tmp_path: Path) -> None:
    bot = _bot(tmp_path, min_liquidity_usd=300000)
    rows = _run(bot, _launch() + [_snap("P1", "T1", 26, 1.0)])
    assert [r["reason"] for r in rows if r["type"] == "SKIPPED"] == ["low_liquidity"]
    assert bot.positions == {}


def _trades(day: str, token: str, n: int) -> dict:
    ts = f"{day}T01:{n:02d}:00+00:00"
    rows = [("buy", 100.0), ("sell", 300.0)]
    return {
        "type": "TRADES",
        "ts": ts,
        "pool": f"P{token}",
        "token": token,
        "trades": [{"wallet": "GOOD", "kind": k, "usd": usd, "ts": ts} for k, usd in rows],
    }


def test_a_new_moonbot_run_rebuilds_the_wallet_follow_list(
    _isolated_data: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The version change archives the run, but the books relearn every recorded day."""
    monkeypatch.setenv("TRADER_CONFIGS_DIR", str(SHIPPED_CONFIGS))
    today = datetime.now(UTC).date().isoformat()
    feed = _isolated_data / "meme" / "recorder"
    feed.mkdir(parents=True)
    events = [_trades(today, f"T{n}", n) for n in range(4)]
    (feed / f"{today}.jsonl").write_text("".join(json.dumps(e) + "\n" for e in events))
    follow = _isolated_data / "state" / "meme-follow-wallets.json"
    banned = follow.with_name("meme-follow-banned.json")
    follow.parent.mkdir(parents=True)
    follow.write_text(json.dumps({"updated_utc": "old", "wallets": ["GOOD"]}))
    banned.write_text(json.dumps({"wallets": ["BAD"]}))
    state = follow.with_name("moonbot.json")
    state.write_text(json.dumps({"run_start": f"{today}T00:30:00+00:00", "version": 4}))
    ledger = follow.with_name("moonbot-ai.jsonl")
    ledger.write_text("{}\n")
    cmd = ["meme", "moonbot", "run", "--config", str(_resolved(tmp_path))]
    r = CliRunner().invoke(app, [*cmd, "--polls", "1", "--poll-s", "0"])
    assert r.exit_code == 0 and "archived to" in r.output, r.output
    written = json.loads(follow.read_text())
    assert written["wallets"] == ["GOOD"] and written["updated_utc"] != "old"
    assert json.loads(banned.read_text()) == {"wallets": ["BAD"]}
    old = next((_isolated_data / "archive" / "moonbot").iterdir())
    assert {p.name for p in old.iterdir()} >= {"moonbot.json", "moonbot-ai.jsonl"}
