"""ADR-092: Moonbot buys a coin once per run, whichever pool it trades in."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from trader.cli.main import app
from trader.meme.moonbot import Moonbot
from trader.meme.params import load_moonbot_params

from .test_moonbot import _bot, _hot, _launch, _resolved, _run, _snap, _t


def _two_pools(second: str = "T1") -> list[dict]:
    """Pools P1 (T1) and P2 (``second``) launch together and signal on the same minute."""
    rows = _launch("P1", "T1") + _launch("P2", second)
    return sorted(rows, key=lambda e: e["ts"])


def _reasons(rows: list[dict]) -> list[str]:
    return [r["reason"] for r in rows if r["type"] == "SKIPPED"]


def test_two_pools_signalling_together_buy_the_coin_once(tmp_path: Path) -> None:
    bot = _bot(tmp_path)
    _run(bot, _two_pools())
    _run(bot, [_snap("P1", "T1", 26, 1.2), _snap("P2", "T1", 26, 1.2)])
    assert list(bot.positions) == ["P1"]
    assert _reasons(_run(bot, [_hot("P2", "T1", 27, 1.2), _hot("P2", "T1", 28, 1.2)])) == [
        "coin_already_bought"
    ]


def test_a_closed_coin_is_not_bought_again_in_another_pool(tmp_path: Path) -> None:
    bot = _bot(tmp_path)
    _run(bot, _two_pools())
    _run(bot, [_snap("P1", "T1", 26, 1.2), _snap("P1", "T1", 27, 0.4)])
    assert bot.closed and not bot.positions
    _run(bot, [_hot("P2", "T1", 28, 1.2), _hot("P2", "T1", 29, 1.2)])
    assert bot.positions == {}


def test_different_coins_still_fill_their_own_slots(tmp_path: Path) -> None:
    bot = _bot(tmp_path)
    _run(bot, _two_pools("T2"))
    _run(bot, [_snap("P1", "T1", 26, 1.2), _snap("P2", "T2", 26, 1.2)])
    assert set(bot.positions) == {"P1", "P2"}


def test_buys_before_the_rule_started_replay_unchanged_and_still_count(tmp_path: Path) -> None:
    params = load_moonbot_params(_resolved(tmp_path))
    old = Moonbot(params, one_buy_per_coin_from=_t(27))
    _run(old, _two_pools() + _launch("P3", "T1")[:-1])
    _run(old, [_snap("P1", "T1", 26, 1.2), _snap("P2", "T1", 26, 1.2)])
    assert set(old.positions) == {"P1", "P2"}
    assert all(p.stop_price > 0 for p in old.positions.values())
    assert _reasons(_run(old, [_hot("P3", "T1", 28, 1.2)])) == ["coin_already_bought"]


@pytest.mark.parametrize("account", ["", "500"])
def test_a_restart_keeps_the_run_and_its_duplicate_positions(
    _isolated_data: Path, tmp_path: Path, account: str
) -> None:
    name = f"moonbot-{account}" if account else "moonbot"
    state = _isolated_data / "state" / f"{name}.json"
    state.parent.mkdir(parents=True)
    run = {"run_start": _t(0), "journaled_until": _t(26), "version": 4}
    state.write_text(json.dumps(run))
    feed = _isolated_data / "meme" / "recorder"
    feed.mkdir(parents=True)
    rows = _two_pools() + [_snap("P1", "T1", 26, 1.2), _snap("P2", "T1", 26, 1.2)]
    (feed / "2026-12-15.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    cmd = ["meme", "moonbot", "run", "--config", str(_resolved(tmp_path))]
    cmd += ["--polls", "1", "--poll-s", "0", "--account", account]

    starts = []
    for _ in range(2):  # the second restart must not move the rule's start
        r = CliRunner().invoke(app, cmd)
        assert r.exit_code == 0, r.output
        saved = json.loads(state.read_text())
        starts.append(saved.pop("one_buy_per_coin_from"))
        assert saved == run
        summary = json.loads((state.parent / f"{name}-summary.json").read_text())
        assert [p["pool"] for p in summary["open"]] == ["P1", "P2"]
    assert starts[0] == starts[1] > _t(26)
    assert not (_isolated_data / "archive").exists()


def test_the_running_bot_applies_the_saved_start_time(_isolated_data: Path, tmp_path: Path) -> None:
    state = _isolated_data / "state" / "moonbot.json"
    state.parent.mkdir(parents=True)
    run = {"run_start": _t(0), "journaled_until": "", "version": 4}
    state.write_text(json.dumps(run | {"one_buy_per_coin_from": _t(1)}))
    feed = _isolated_data / "meme" / "recorder"
    feed.mkdir(parents=True)
    rows = _two_pools() + [_snap("P1", "T1", 26, 1.2), _hot("P2", "T1", 26, 1.2)]
    rows.append(_hot("P2", "T1", 27, 1.2))
    (feed / "2026-12-15.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    cmd = ["meme", "moonbot", "run", "--config", str(_resolved(tmp_path))]
    assert CliRunner().invoke(app, [*cmd, "--polls", "1", "--poll-s", "0"]).exit_code == 0
    log = (_isolated_data / "logs" / "moonbot-events.jsonl").read_text().splitlines()
    journal = [json.loads(line) for line in log]
    assert [r["pool"] for r in journal if r["type"] == "OPENED"] == ["P1"]
    assert "coin_already_bought" in _reasons(journal)


def test_a_new_run_starts_with_the_rule_on(_isolated_data: Path, tmp_path: Path) -> None:
    (_isolated_data / "meme" / "recorder").mkdir(parents=True)
    cmd = ["meme", "moonbot", "run", "--config", str(_resolved(tmp_path))]
    assert CliRunner().invoke(app, [*cmd, "--polls", "1", "--poll-s", "0"]).exit_code == 0
    state = json.loads((_isolated_data / "state" / "moonbot.json").read_text())
    assert state["one_buy_per_coin_from"] == state["run_start"]
