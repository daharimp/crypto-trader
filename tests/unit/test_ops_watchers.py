"""ADR-072: the watchdog over the watchers (right run on every bot, every feed reporting)."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from trader.ops.watchers import (
    Feed,
    RunSpec,
    check_feeds,
    check_moonbot,
    check_perps_runs,
    check_trading,
    check_unexpected,
    last_trade_time,
    load_watch_config,
    parse_ops_log,
)

NOW = datetime(2026, 12, 15, 3, 0, tzinfo=UTC)
SPEC = RunSpec(14, Decimal("10000"), frozenset({"BTC", "ETH", "SOL"}))


def _perps(path: Path, *, version: int = 14, start: str = "10000", markets: tuple = ()) -> Path:
    meta = {
        "config_version": version,
        "start_equity_usd": start,
        "markets": list(markets or ("BTC", "ETH", "SOL")),
    }
    path.write_text(json.dumps({"meta": meta, "account": {"positions": {}}}))
    return path


def test_runs_matching_config_are_quiet(tmp_path: Path) -> None:
    problems, rows = check_perps_runs({"main": (_perps(tmp_path / "s.json"), SPEC)})
    assert problems == []
    assert rows[0]["config_version"] == 14 and rows[0]["start_usd"] == 10000.0


def test_run_on_old_code_and_old_balance_alerts(tmp_path: Path) -> None:
    # The 2026-12-15 case: bots came back at $2,500 on the previous settings.
    state = _perps(tmp_path / "s.json", version=13, start="2500", markets=("BTC", "TRX"))
    problems, _ = check_perps_runs({"main": (state, SPEC)})
    keys = {p.key: p for p in problems}
    assert set(keys) == {"run:main:version", "run:main:start", "run:main:markets"}
    assert all(p.severity == "alert" for p in problems)
    assert "$2,500" in keys["run:main:start"].message
    assert "$10,000" in keys["run:main:start"].message
    assert "TRX" in keys["run:main:markets"].message


def test_runs_skip_missing_state_and_unloadable_config(tmp_path: Path) -> None:
    good = _perps(tmp_path / "s.json", version=1)
    problems, rows = check_perps_runs({"a": (tmp_path / "missing.json", SPEC), "b": (good, None)})
    assert problems == [] and rows == []


def _moon(
    tmp_path: Path,
    *,
    version: int = 3,
    equity: float = 10000,
    pnl: float = 0,
    updated: datetime = NOW,
    open_: list | None = None,
) -> tuple[Path, Path]:
    state, summary = tmp_path / "moonbot.json", tmp_path / "moonbot-summary.json"
    state.write_text(json.dumps({"version": version, "run_start": "2026-12-15T01:19:12+00:00"}))
    summary.write_text(
        json.dumps(
            {
                "equity_usd": equity,
                "net_pnl_usd": pnl,
                "open": open_ or [],
                "updated_utc": updated.isoformat(),
            }
        )
    )
    return state, summary


def test_moonbot_healthy(tmp_path: Path) -> None:
    state, summary = _moon(tmp_path, equity=10250, pnl=250)
    problems, row = check_moonbot(state, summary, 3, Decimal("10000"), NOW)
    assert problems == [] and row is not None and row["config_version"] == 3


def test_moonbot_stale_old_version_and_wrong_start(tmp_path: Path) -> None:
    state, summary = _moon(tmp_path, version=2, equity=2500, updated=NOW - timedelta(hours=1))
    problems, _ = check_moonbot(state, summary, 3, Decimal("10000"), NOW)
    assert {p.key for p in problems} == {
        "moonbot:stale",
        "run:moonbot:version",
        "run:moonbot:start",
    }


def test_moonbot_start_waits_while_positions_are_open(tmp_path: Path) -> None:
    state, summary = _moon(tmp_path, equity=8000, open_=[{"token": "x"}])
    problems, _ = check_moonbot(state, summary, 3, Decimal("10000"), NOW)
    assert problems == []


def test_moonbot_missing_and_unreadable(tmp_path: Path) -> None:
    problems, row = check_moonbot(tmp_path / "no.json", tmp_path / "no2.json", 3, None, NOW)
    assert [p.severity for p in problems] == ["warn"] and row is None
    (tmp_path / "m.json").write_text("{")
    problems, _ = check_moonbot(tmp_path / "m.json", tmp_path / "no2.json", 3, None, NOW)
    assert problems[0].key == "moonbot:state" and problems[0].severity == "alert"


def _journal(path: Path, rows: list[dict]) -> Path:
    path.write_text("\n".join(json.dumps(r) for r in rows) + "\n")
    return path


def test_last_trade_time_reads_both_journal_shapes(tmp_path: Path) -> None:
    perps = _journal(
        tmp_path / "p.jsonl",
        [
            {"event": "OPENED", "at_utc": "2026-12-14T01:00:00+00:00"},
            {"event": "AI_DECISION", "at_utc": "2026-12-15T02:00:00+00:00"},
        ],
    )
    moon = _journal(
        tmp_path / "m.jsonl",
        [{"type": "CLOSED", "ts": "2026-12-15T00:00:00+00:00"}, {"type": "SKIPPED", "ts": "x"}],
    )
    assert last_trade_time(perps) == datetime(2026, 12, 14, 1, tzinfo=UTC)
    assert last_trade_time(moon) == datetime(2026, 12, 15, 0, tzinfo=UTC)
    assert last_trade_time(tmp_path / "none.jsonl") is None


def test_quiet_only_when_flat_and_past_the_limit(tmp_path: Path) -> None:
    old = _journal(
        tmp_path / "old.jsonl", [{"event": "CLOSED", "at_utc": "2026-12-12T00:00:00+00:00"}]
    )
    fresh = _journal(
        tmp_path / "new.jsonl", [{"event": "OPENED", "at_utc": "2026-12-15T00:00:00+00:00"}]
    )
    bots = {
        "main": (old, False, None),  # flat, last trade 3 days ago -> quiet
        "degen": (old, True, None),  # holding positions -> fine
        "spot-perps": (fresh, False, None),  # traded 3h ago -> fine
        "moonbot": (tmp_path / "missing.jsonl", False, NOW - timedelta(hours=2)),  # new run
        "other": (old, False, None),  # no limit configured -> not checked
    }
    limits = {"main": 48, "degen": 24, "spot-perps": 72, "moonbot": 24}
    problems = check_trading(bots, limits, NOW)
    assert [p.key for p in problems] == ["quiet:main"]
    assert problems[0].severity == "warn" and "3.1 days" in problems[0].message


def test_unexpected_running_container_is_flagged() -> None:
    rows = [
        {"Service": "paper", "State": "running"},  # retired spot bot's leftover
        {"Service": "perps-top10", "State": "exited"},  # stopped: not a problem
        {"Service": "cli", "State": "running"},
        {"Service": "perps", "State": "running"},
    ]
    problems = check_unexpected(rows)
    assert [p.key for p in problems] == ["container:extra:paper"]
    assert "docker compose stop paper" in problems[0].message


OPS_LOG = """@2026-12-15T02:20:04+00:00
health.json
state/perps-paper.json

@2026-12-15T00:51:34+00:00
reviews/daily-2026-12-14.md
@2026-12-13T00:50:00+00:00
heartbeats/health-check.txt
"""


def test_parse_ops_log() -> None:
    commits = parse_ops_log(OPS_LOG)
    assert len(commits) == 3
    assert commits[0][1] == ["health.json", "state/perps-paper.json"]


def test_feeds_fresh_silent_and_never_seen(tmp_path: Path) -> None:
    (tmp_path / "state").mkdir()
    (tmp_path / "state" / "ai-macro.json").write_text(
        json.dumps({"as_of_utc": (NOW - timedelta(hours=1)).isoformat()})
    )
    feeds = {
        "push": Feed(label="push", where="ops_repo", path="health.json", max_age_hours=2.5),
        "review": Feed(label="review", where="ops_repo", path="reviews/daily-", max_age_hours=27),
        "hc": Feed(label="health check", where="ops_repo", path="heartbeats/", max_age_hours=9),
        "weekly": Feed(label="weekly", where="ops_repo", path="reviews/weekly-", max_age_hours=176),
        "macro": Feed(
            label="macro",
            where="data",
            path="state/ai-macro.json",
            time_field="as_of_utc",
            max_age_hours=4,
        ),
    }
    problems, rows = check_feeds(feeds, tmp_path, OPS_LOG, NOW)
    by_key = {p.key: p.severity for p in problems}
    assert by_key == {"feed:hc": "alert", "feed:weekly": "warn"}
    assert {r["feed"] for r in rows} == set(feeds)


def test_feeds_alert_when_ops_clone_unreadable(tmp_path: Path) -> None:
    feeds = {"push": Feed(label="push", where="ops_repo", path="health.json", max_age_hours=2)}
    problems, rows = check_feeds(feeds, tmp_path, "", NOW)
    assert [p.key for p in problems] == ["feeds:ops-repo"] and rows == []


def test_repo_watch_config_loads_and_rejects_bad_files(tmp_path: Path) -> None:
    cfg = load_watch_config(Path("configs/ops/watchers.yaml"))
    assert {"status_push", "daily_review", "ai_macro"} <= set(cfg.feeds)
    assert cfg.quiet_hours["degen"] == 24
    bad = tmp_path / "w.yaml"
    bad.write_text(
        "schema_version: '1.0.0'\n"
        "feeds: {x: {label: x, where: nowhere, path: p, max_age_hours: 1}}\n"
    )
    with pytest.raises(ValueError):
        load_watch_config(bad)
    with pytest.raises(ValueError):
        load_watch_config(tmp_path / "missing.yaml")


def test_health_cli_includes_watchers(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from typer.testing import CliRunner

    from trader.cli.ops import app

    monkeypatch.setenv("TRADER_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("TRADER_CONFIGS_DIR", str(Path("configs").resolve()))
    containers = tmp_path / "c.json"
    containers.write_text(json.dumps([{"Service": "paper", "State": "running"}]))
    log = tmp_path / "log.txt"
    log.write_text(OPS_LOG)
    result = CliRunner().invoke(app, ["--containers", str(containers), "--ops-log", str(log)])
    assert result.exit_code == 0, result.output
    snap = json.loads((tmp_path / "ops" / "health.json").read_text())
    assert {f["feed"] for f in snap["watchers"]["feeds"]} >= {"status_push", "daily_review"}
    assert any(p["key"] == "container:extra:paper" for p in snap["problems"])


def test_moonbot_twin_problems_carry_its_own_name(tmp_path: Path) -> None:
    state, summary = _moon(tmp_path, version=2, equity=10000, updated=NOW - timedelta(hours=1))
    problems, row = check_moonbot(state, summary, 1, Decimal("500"), NOW, name="moonbot-500")
    assert {p.key for p in problems} == {
        "moonbot-500:stale",
        "run:moonbot-500:version",
        "run:moonbot-500:start",
    }
    assert all("Moonbot 500" in p.message for p in problems)
    assert row is not None and row["bot"] == "moonbot-500"
