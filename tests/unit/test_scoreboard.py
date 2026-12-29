"""ADR-105: the AI scoreboard compares each account with its rules-only copy, report only."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from trader.cli.main import app
from trader.perps import scoreboard as sb

T0 = datetime(2026, 12, 1, tzinfo=UTC)
H4 = timedelta(hours=4)
Rows = list[dict[str, Any]]


def _at(bar: float, minute: int = 2) -> str:
    return (T0 + bar * H4 + timedelta(minutes=minute)).isoformat()


def _trade(bar: int, r: float, coin: str = "BTC", late: int = 2, **stamp: str) -> Rows:
    """A $1,000 long with a 10% stop (1R = $100) that made ``r`` R after fees."""
    return [
        {"event": "OPENED", "at_utc": _at(bar, late), "market": coin, "side": "long",
         "entry": "100", "stop_price": "90", "size_usd": "1000", "collateral_usd": "100",
         "fee_usd": "1", **stamp},
        {"event": "CLOSED", "at_utc": _at(bar + 2, late), "market": coin, "side": "long",
         "exit": "100", "pnl_usd": str(r * 100 + 2), "fees_usd": "1", "reason": "STOP_LOSS"},
    ]  # fmt: skip


def _call(bar: int, action: str, coin: str = "BTC", applied: bool = True) -> dict[str, Any]:
    return {"event": "AI_DECISION", "at_utc": _at(bar), "market": coin, "side": "long",
            "action": action, "applied": applied}  # fmt: skip


def _base(bar: int = 0, equity: str = "100") -> dict[str, Any]:
    return {"event": "AI_AUTHORITY_BASELINE", "at_utc": _at(bar), "equity_usd": equity,
            "shadow_equity_usd": "100"}  # fmt: skip


def _revoked(bar: int, own: str) -> dict[str, Any]:
    return {"event": "AI_AUTHORITY_REVOKED", "at_utc": _at(bar), "own_return_pct": own,
            "ai_now": "act"}  # fmt: skip


def _equity(values: list[float]) -> Rows:
    return [
        {"at_utc": (T0 + i * H4).isoformat(), "equity_usd": str(v)} for i, v in enumerate(values)
    ]


FLAT = _equity([100.0] * 30)


def _write(logs: Path, stem: str, events: Rows, equity: Rows = FLAT) -> None:
    logs.mkdir(parents=True, exist_ok=True)
    events = sorted(events, key=lambda e: e["at_utc"])
    for kind, rows in (("events", events), ("equity", equity)):
        (logs / f"{stem}-{kind}.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))


# --- where the difference comes from ---------------------------------------------------------
def test_matched_skipped_and_ai_only_trades_are_kept_apart() -> None:
    ai = [_base(), *_trade(1, -0.5), _call(2, "tighten_stop"), _call(7, "skip", "ETH"),
          *_trade(13, 2.0, "SOL")]  # fmt: skip
    rules = [*_trade(1, -1.0, late=5), *_trade(7, -1.0, "ETH", late=5), *_trade(20, 0.5, "XRP")]
    b = sb.account_board(ai, FLAT, rules, FLAT)
    assert (b["matched"]["trades"], b["matched"]["sum_r"]) == (1, 0.5)
    assert (b["skipped"]["trades"], b["skipped"]["sum_r"]) == (1, 1.0)  # avoided a 1R loss
    assert (b["missed"]["trades"], b["missed"]["sum_r"]) == (1, -0.5)  # no skip explains it
    assert (b["ai_only"]["trades"], b["ai_only"]["sum_r"]) == (1, 2.0)
    assert b["all_trades"]["events"] == 4 and b["all_trades"]["mean_r"] == 0.75


def test_a_skip_that_only_delays_the_entry_is_a_matched_trade() -> None:
    ai = [_base(), _call(1, "skip"), *_trade(3, 1.0)]
    b = sb.account_board(ai, FLAT, _trade(1, 0.2), FLAT)
    assert b["matched"]["trades"] == 1 and b["skipped"]["trades"] == 0
    ((action, trade, effect, why),) = b["_calls"]
    assert (action, why) == ("skip", "") and trade is not None
    assert effect == pytest.approx(0.8)


def test_open_trades_wait_and_are_counted() -> None:
    ai = [_base(), *_trade(1, 1.0)[:1], _call(2, "take_profit")]
    b = sb.account_board(ai, FLAT, _trade(1, 0.2), FLAT)
    assert b["matched"]["trades"] == 0 and b["matched"]["open_or_no_stop"] == 1
    assert b["_calls"][0][3] == "still open"


# --- the window ------------------------------------------------------------------------------
@pytest.mark.parametrize(
    "change",
    [
        {"event": "AI_MODE_CHANGED", "new": "rules"},
        {"event": "SETTINGS_CHANGED", "changed": {"ai_authority": {"to": "full"}}},
        {"event": "AI_AUTHORITY_REVOKED", "own_return_pct": "-6.00", "ai_now": "act"},
        {"event": "AI_AUTHORITY_REVOKED", "own_return_pct": "0.00", "ai_now": "act"},
    ],
)
def test_the_window_starts_at_the_latest_mode_change(change: dict[str, Any]) -> None:
    """Bar 10 closed before the change, so its -6% move belongs to the old mode."""
    ai_eq = _equity([100.0] * 10 + [94.0] * 10 + [96.0] * 10)
    ai = [_base(), *_trade(2, 1.0), {**change, "at_utc": _at(10)}, *_trade(12, 1.0)]
    b = sb.account_board(ai, ai_eq, [*_trade(2, 0.0), *_trade(12, 0.0)], FLAT)
    assert b["window_from_event"]["event"] == change["event"]
    assert b["return_gap"]["from_utc"] == (T0 + 10 * H4).isoformat()
    assert b["matched"]["trades"] == 1  # the first trade is older than the mode
    assert b["gap_since_baseline"]["gap_pts"] == -4.0


def test_a_baseline_taken_again_with_a_mode_change_starts_at_the_same_bar() -> None:
    """The new baseline names bar 9's equity, but bar 10 also closed before the change."""
    ai = [_base(), {"event": "AI_MODE_CHANGED", "at_utc": _at(10), "new": "full"}, _base(10)]
    b = sb.account_board(ai, _equity([100.0] * 10 + [94.0] * 20), _trade(1, 1.0), FLAT)
    assert b["return_gap"]["from_utc"] == (T0 + 10 * H4).isoformat()
    assert b["return_gap"]["gap_pts"] == 0


def test_a_pullback_is_read_against_the_newest_baseline() -> None:
    """The move of bar 20 set it off, so that bar's trades still ran under the old mode."""
    ai_eq = _equity([120.0] * 5 + [100.0] * 14 + [99.0] + [94.0] * 10)
    ai = [_base(0, "120"), {"event": "AI_MODE_CHANGED", "at_utc": _at(6), "new": "full"},
          _base(6, "100"), _revoked(20, "-6.00")]  # fmt: skip
    b = sb.account_board(ai, ai_eq, _trade(20, 1.0), FLAT)
    assert b["return_gap"]["gap_pts"] == 0
    assert b["missed"]["trades"] == 0


@pytest.mark.parametrize("late", [2, 3, 7])
def test_a_pair_opened_on_the_bar_of_a_mode_change_stays_a_pair(late: int) -> None:
    """The copy may decide a minute before or after its account."""
    change = {"event": "AI_MODE_CHANGED", "at_utc": _at(10, 3), "new": "full"}
    b = sb.account_board(
        [_base(), change, *_trade(10, 1.0, late=3)], FLAT, _trade(10, 0.0, late=late), FLAT
    )
    assert [b[k]["trades"] for k in ("matched", "ai_only", "missed")] == [1, 0, 0]


@pytest.mark.parametrize(("at_the_end", "counted"), [(True, 0), (False, 1)])
def test_trades_of_the_revoking_cycle_follow_the_mode_they_opened_under(
    at_the_end: bool, counted: int
) -> None:
    """The guard runs before and after a cycle's decisions; the log order tells which."""
    trade, pulled = _trade(10, 1.0), _revoked(10, "-6.00")
    cycle = [trade[0], pulled] if at_the_end else [pulled, trade[0]]
    ai = [_base(), *cycle, trade[1]]
    b = sb.account_board(ai, FLAT, _trade(10, 0.0, late=5), FLAT)
    assert [b[k]["trades"] for k in ("matched", "ai_only", "missed")] == [counted, 0, 0]


def test_other_settings_changes_and_unmatched_bars_do_not_move_the_window() -> None:
    other = {"event": "SETTINGS_CHANGED", "at_utc": _at(10), "changed": {"trend_read": {}}}
    old = {"event": "SETTINGS_CHANGED", "at_utc": _at(11), "from_version": 1}  # no values recorded
    b = sb.account_board([_base(), other, old], FLAT, _trade(1, 1.0), FLAT[:20])
    assert b["window_from_event"]["event"] == "AI_AUTHORITY_BASELINE"
    assert b["return_gap"]["bars"] == 19  # only bars both accounts have


# --- readable yet? ---------------------------------------------------------------------------
def test_readable_needs_events_days_and_a_small_spread_whatever_the_sign() -> None:
    days = [f"2026-12-{d:02d}" for d in range(1, 13)]
    tight = [(d, x) for d in days for x in (0.05, -0.05)]
    assert sb.summary(tight)["readable"]  # no effect, clearly
    assert sb.summary([(d, x + 0.5) for d, x in tight])["readable"]
    assert not sb.summary(tight[:18])["readable"]  # too few events
    assert not sb.summary([(d, x) for d in days[:9] for x in (0.05, -0.05, 0.0)])["readable"]
    assert not sb.summary([(d, x * 20) for d, x in tight])["readable"]  # too noisy


def test_events_of_one_day_that_move_together_widen_the_range() -> None:
    days = [f"2026-12-{d:02d}" for d in range(1, 13)]
    together = sb.summary([(d, (-1) ** i * 0.3) for i, d in enumerate(days) for _ in range(4)])
    apart = sb.summary([(d, s * 0.3) for d in days for s in (1, -1, 1, -1)])
    assert together["events"] == apart["events"] == 48
    assert together["detectable_r"] > 1.9 * apart["detectable_r"]
    assert apart["readable"] and not together["readable"]


def test_no_trades_is_not_readable() -> None:
    s = sb.summary([])
    assert (s["events"], s["mean_r"], s["range95_r"], s["readable"]) == (0, None, None, False)


# --- the whole report ------------------------------------------------------------------------
def test_twins_count_once_and_versions_split_the_results(tmp_path: Path) -> None:
    new = {"code_version": "abc1234", "ai_version": "f00"}
    for stem, r in (("big", 1.0), ("small", 0.5)):
        calls = [_call(2, "tighten_stop"), _call(2, "take_profit"), _call(3, "tighten_stop")]
        _write(tmp_path, stem, [_base(), *_trade(1, r), *calls, *_trade(13, 0.0, **new)])
        _write(tmp_path, f"{stem}-rules", [*_trade(1, 0.0), *_trade(13, 0.0)])
    r = sb.build(tmp_path, {s: (s, f"{s}-rules") for s in ("big", "small")}, T0)
    tight = r["actions_since_baseline"]["tighten_stop"]
    assert (tight["applied_calls"], tight["events"], tight["mean_r"]) == (4, 1, 0.75)
    rows = {(v["code_version"], v["ai_version"]): v["events"] for v in r["versions_since_baseline"]}
    assert rows == {("unknown", "unknown"): 1, ("abc1234", "f00"): 1}
    assert r["all_accounts_since_baseline"]["events"] == 2


def test_one_broken_log_does_not_hide_the_others(tmp_path: Path) -> None:
    _write(tmp_path, "good", [_base(), *_trade(1, 1.0)])
    _write(tmp_path, "copy", _trade(1, 0.0))
    _write(tmp_path, "odd", [_base(), {"event": "OPENED", "at_utc": _at(1), "market": "BTC"}])
    (tmp_path / "good-events.jsonl").open("a").write('{"half a li')
    r = sb.build(
        tmp_path, {"odd": ("odd", "copy"), "none": ("x", "y"), "good": ("good", "copy")}, T0
    )
    assert "KeyError" in r["accounts"]["odd"]["error"]
    assert "no AI baseline" in r["accounts"]["none"]["error"]
    assert r["accounts"]["good"]["matched"]["sum_r"] == 1.0
    assert "| odd | KeyError" in sb.render_markdown(r)


def test_an_approval_account_is_never_readable_nor_pooled(tmp_path: Path) -> None:
    asked = {"event": "APPROVAL_PROPOSED", "at_utc": _at(1), "market": "BTC"}
    _write(tmp_path, "h", [_base(), asked, _call(1, "skip")])
    _write(tmp_path, "c", _trade(1, 1.0))
    r = sb.build(tmp_path, {"h": ("h", "c")}, T0)
    assert r["accounts"]["h"]["waits_for_approval"]
    assert not r["accounts"]["h"]["all_trades"]["readable"]
    assert r["actions_since_baseline"] == {} and r["all_accounts_since_baseline"]["events"] == 0


def test_the_command_writes_both_files(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TRADER_DATA_DIR", str(tmp_path))
    _write(tmp_path / "logs", "perps-paper", [_base(), *_trade(1, 1.0)])
    _write(tmp_path / "logs", "perps-main-rules", _trade(1, 0.5))
    r = CliRunner().invoke(app, ["audit", "scoreboard"])
    assert r.exit_code == 0, r.output
    folder = tmp_path / "reports" / "audit"
    data = json.loads((folder / "scoreboard.json").read_text())
    assert data["accounts"]["main"]["matched"]["sum_r"] == 0.5
    assert "readable yet?" in (folder / "scoreboard.md").read_text()
    assert sorted(p.name for p in folder.iterdir()) == ["scoreboard.json", "scoreboard.md"]
