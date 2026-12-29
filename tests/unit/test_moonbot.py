"""ADR-069: Moonbot, the meme coin paper bot, on synthetic recorder events."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
import yaml
from typer.testing import CliRunner

from trader.cli.main import app
from trader.meme.feed import Tail, read_events
from trader.meme.moonbot import Moonbot
from trader.meme.params import (
    MoonbotConfigUnresolvedError,
    load_moonbot_file,
    load_moonbot_params,
    unresolved,
)
from trader.meme.signals import PoolSignals
from trader.meme.wallets import ScamBook, WalletBook

ROOT = Path(__file__).resolve().parents[2]
SHIPPED = ROOT / "configs" / "meme" / "moonbot.yaml"
T0 = datetime(2026, 12, 15, 0, 0, tzinfo=UTC)
PROPOSED = {
    "stop_loss_pct": 35,
    "max_open_positions": 5,
    "daily_loss_limit_pct": 20,
    "take_profit_1_x": 2,
    "take_profit_1_close_pct": 50,
    "take_profit_2_x": 4,
    "take_profit_2_close_pct": 25,
    "trail_pct_after_tp2": 35,
    "time_stop_hours": 6,
    "time_stop_min_gain_pct": 20,
    "swap_fee_pct": 1,
    "network_fee_usd": 0.05,
    "min_liquidity_usd": 50000,  # the synthetic pools here hold $60-80k; v5 ships $300k
}


def _resolved(tmp_path: Path, **override: Any) -> Path:
    raw = yaml.safe_load(SHIPPED.read_text())
    for key, value in {**PROPOSED, **override}.items():
        if key in raw["filters"]:
            raw["filters"][key] = value
            continue
        section = "costs" if key in raw["costs"] else "risk"
        raw[section][key] = {
            "value": value,
            "status": "approved",
            "ref": "TEST",
            "approved_by": "test",
            "approved_on": "2026-12-15",
        }
    path = tmp_path / "moonbot.yaml"
    path.write_text(yaml.safe_dump(raw))
    return path


def _t(minutes: float) -> str:
    return (T0 + timedelta(minutes=minutes)).isoformat()


def _safety(pool: str, token: str, minutes: float, creator: str = "C1", **kw: Any) -> dict:
    return {
        "type": "SAFETY",
        "ts": _t(minutes),
        "pool": pool,
        "token": token,
        "check": 0,
        "mint_authority_revoked": True,
        "freeze_authority_revoked": True,
        "creator": creator,
        "top10_pct_ex_pools": 12.0,
        "lp_locked_pct": 0.0,
        "insider_networks": 0,
        "rugged": False,
        "top_holders": [],
        **kw,
    }


def _snap(pool: str, token: str, minutes: float, price: float, liq: float = 80000.0) -> dict:
    return {
        "type": "SNAPSHOT",
        "ts": _t(minutes),
        "pool": pool,
        "token": token,
        "price_usd": price,
        "liquidity_usd": liq,
    }


def _trades(pool: str, token: str, minutes: float, rows: list[tuple[str, str, float]]) -> dict:
    return {
        "type": "TRADES",
        "ts": _t(minutes),
        "pool": pool,
        "token": token,
        "check": 0,
        "trades": [
            {"tx": f"{w}{k}{minutes}", "wallet": w, "kind": k, "usd": usd, "ts": _t(minutes - 1)}
            for w, k, usd in rows
        ],
    }


def _history() -> list[dict]:
    """Wallets A and B each double their money on three earlier coins (they become smart)."""
    out: list[dict] = []
    for i in range(3):
        out.append(
            _trades(
                f"old{i}",
                f"oldtok{i}",
                -600 + i,
                [("A", "buy", 100), ("A", "sell", 200), ("B", "buy", 50), ("B", "sell", 120)],
            )
        )
    return out


def _hot(pool: str, token: str, minutes: float, price: float, liq: float = 80000.0) -> dict:
    """A snapshot that passes every market check (volume, buyers, depth, VWAP, momentum)."""
    return {
        **_snap(pool, token, minutes, price, liq),
        "volume_m5_usd": 5000.0,
        "volume_h1_usd": 20000.0,
        "buys_m5": 40,
        "sells_m5": 20,
        "change_m5_pct": 3.0,
        "change_h1_pct": 15.0,
    }


def _quiet(pool: str, token: str, minutes: float, price: float, liq: float = 60000.0) -> dict:
    """A snapshot with light, even trading: it passes no market check."""
    return {
        **_snap(pool, token, minutes, price, liq),
        "volume_m5_usd": 500.0,
        "volume_h1_usd": 6000.0,
        "buys_m5": 5,
        "sells_m5": 5,
        "change_m5_pct": 0.0,
        "change_h1_pct": 0.0,
    }


def _launch(
    pool: str = "P1", token: str = "T1", creator: str = "C1", hot: bool = True
) -> list[dict]:
    """A coin's first 25 minutes; with ``hot`` its market heats up at minute 25."""
    return [
        {
            "type": "POOL_SEEN",
            "ts": _t(0),
            "pool": pool,
            "token": token,
            "created_utc": _t(0),
            "price_usd": 1.0,
            "liquidity_usd": 60000.0,
        },
        _quiet(pool, token, 1, 1.0),
        _safety(pool, token, 2, creator=creator),
        *[_quiet(pool, token, m, 1.0) for m in (5, 10, 15, 20)],
        _trades(pool, token, 20, [("A", "buy", 300), ("B", "buy", 200), ("Z", "buy", 5)]),
        (_hot if hot else _quiet)(pool, token, 25, 1.2),
    ]


def _bot(tmp_path: Path, **override: Any) -> Moonbot:
    return Moonbot(load_moonbot_params(_resolved(tmp_path, **override)))


def _run(bot: Moonbot, events: list[dict]) -> list[dict]:
    return [r for e in events for r in bot.step(e)]


# -- settings --------------------------------------------------------------------------------


def test_shipped_settings_are_the_owner_approved_values() -> None:
    cfg = load_moonbot_file(SHIPPED)
    assert cfg.mode == "paper" and unresolved(cfg) == []
    p = load_moonbot_params(SHIPPED)
    assert p.starting_balance_usd == 10000 and p.position_pct_of_equity == 10
    assert p.stop_loss_pct == 35 and p.max_open_positions == 5
    assert (p.take_profit_1_x, p.take_profit_1_close_pct) == (2, 50)
    assert (p.take_profit_2_x, p.take_profit_2_close_pct) == (4, 25)
    assert p.trail_pct_after_tp2 == 35 and p.time_stop_hours == 6
    assert p.time_stop_min_gain_pct == 20
    assert p.swap_fee_pct == 1 and p.network_fee_usd == Decimal("0.05")
    assert p.version == 5 and p.filters.min_liquidity_usd == 300000  # UD-50


def _with_tbd(tmp_path: Path) -> Path:
    raw = yaml.safe_load(SHIPPED.read_text())
    raw["risk"]["stop_loss_pct"] = {"value": "TBD", "status": "unresolved", "ref": "TEST"}
    path = tmp_path / "tbd.yaml"
    path.write_text(yaml.safe_dump(raw))
    return path


def test_a_tbd_value_still_fails_closed(tmp_path: Path) -> None:
    with pytest.raises(MoonbotConfigUnresolvedError):
        load_moonbot_params(_with_tbd(tmp_path))


def test_cli_run_refuses_while_a_value_is_tbd(_isolated_data: Path, tmp_path: Path) -> None:
    r = CliRunner().invoke(app, ["meme", "moonbot", "run", "--config", str(_with_tbd(tmp_path))])
    assert r.exit_code == 3 and "owner approval needed" in r.output


# -- entries and fills -----------------------------------------------------------------------


def test_a_strong_market_buys_without_any_wallet_and_fills_at_the_next_snapshot(
    tmp_path: Path,
) -> None:
    bot = _bot(tmp_path)
    rows = _run(bot, _launch())  # no wallet history: no wallet is proven
    assert not [r for r in rows if r["type"] == "OPENED"]  # waits for the next snapshot
    opened = _run(bot, [_snap("P1", "T1", 26, 1.3)])
    assert [r["type"] for r in opened] == ["OPENED"]
    o = opened[0]
    assert o["usd"] == pytest.approx(1000.0)  # 10% of $10,000
    assert o["price"] == 1.3 and o["wallets"] == []
    assert o["market_score"] == 8 and o["score"] == 8
    assert {"volume_turnover", "buy_pressure", "above_vwap"} <= set(o["checks"])
    # Reason: costs make the effective entry worse than the snapshot: 1% fee + 2*1000/80000.
    assert o["entry_price"] == pytest.approx(1.3 * (1 + 0.01 + 0.025))
    assert o["stop_price"] == pytest.approx(o["entry_price"] * 0.65)
    assert bot.cash == pytest.approx(10000 - 1000.05)


def test_proven_wallets_add_weight_and_are_recorded(tmp_path: Path) -> None:
    bot = _bot(tmp_path)
    _run(bot, _history() + _launch())
    o = _run(bot, [_snap("P1", "T1", 26, 1.3)])[0]
    assert o["wallets"] == ["A", "B"] and "smart_wallet_early" in o["checks"]
    assert o["score"] > o["market_score"]


def test_wallets_and_social_alone_never_buy(tmp_path: Path) -> None:
    bot = _bot(tmp_path)
    quiet = _launch(hot=False)
    quiet[-1] |= {"x_linked": True, "website": True, "boosts": 3}
    rows = _run(bot, _history() + quiet + [_snap("P1", "T1", 26, 1.3)])
    assert not [r for r in rows if r["type"] in ("OPENED", "SKIPPED")]


def test_a_failed_safety_check_is_skipped_once(tmp_path: Path) -> None:
    bot = _bot(tmp_path)
    launch = _launch()
    launch[2] = _safety("P1", "T1", 2, mint_authority_revoked=False)
    rows = _run(bot, launch + [_hot("P1", "T1", 26, 1.25), _hot("P1", "T1", 27, 1.25)])
    skipped = [r for r in rows if r["type"] == "SKIPPED"]
    assert [r["reason"] for r in skipped] == ["mint_authority"]
    assert skipped[0]["score"] >= 6


def test_too_young_and_ran_up_coins_are_skipped(tmp_path: Path) -> None:
    bot = _bot(tmp_path, min_age_min=40)
    assert _run(bot, _launch())[-1]["reason"] == "too_young"

    bot = _bot(tmp_path)
    launch = _launch()
    launch[-1] = _hot("P1", "T1", 25, 6.0)
    assert _run(bot, launch)[-1]["reason"] == "ran_up"


def test_vwap_weights_by_volume_and_a_stretched_price_fails(tmp_path: Path) -> None:
    sig = PoolSignals()
    sig.add_snapshot(_quiet("P", "T", 0, 1.0) | {"volume_m5_usd": 1000.0})
    sig.add_snapshot(_quiet("P", "T", 5, 2.0) | {"volume_m5_usd": 3000.0})
    assert sig.vwap() == pytest.approx(1.75)
    s = load_moonbot_params(_resolved(tmp_path)).signals
    sig.add_snapshot(_hot("P", "T", 6, 2.0))
    assert sig.checks(s)["above_vwap"]
    sig.add_snapshot(_hot("P", "T", 7, 4.0))  # far above where volume traded
    assert not sig.checks(s)["above_vwap"]


def test_signal_points_must_name_every_check(tmp_path: Path) -> None:
    raw = yaml.safe_load(_resolved(tmp_path).read_text())
    del raw["signals"]["points"]["momentum"]
    bad = tmp_path / "bad.yaml"
    bad.write_text(yaml.safe_dump(raw))
    with pytest.raises(ValueError, match="momentum"):
        load_moonbot_params(bad)


def test_events_before_the_run_start_only_teach(tmp_path: Path) -> None:
    bot = Moonbot(load_moonbot_params(_resolved(tmp_path)), trade_from=_t(30))
    _run(bot, _history() + _launch())
    assert _run(bot, [_snap("P1", "T1", 26, 1.3)]) == []
    assert bot.wallets.is_smart("A")


# -- exits -----------------------------------------------------------------------------------


def _opened(tmp_path: Path, **override: Any) -> Moonbot:
    bot = _bot(tmp_path, **override)
    _run(bot, _history() + _launch() + [_snap("P1", "T1", 26, 1.0)])
    assert "P1" in bot.positions
    return bot


def test_a_gap_through_the_stop_fills_at_the_worse_price(tmp_path: Path) -> None:
    bot = _opened(tmp_path)
    closed = _run(bot, [_snap("P1", "T1", 40, 0.4)])
    assert closed[0]["reason"] == "stop" and closed[0]["price"] == 0.4
    assert closed[0]["pnl_pct"] < -60  # far past the 35% stop, as a real gap would be
    assert bot.positions == {}


def test_ladder_banks_profit_and_moves_the_stop_up(tmp_path: Path) -> None:
    bot = _opened(tmp_path)
    pos = bot.positions["P1"]
    entry = pos.entry_price
    rows = _run(bot, [_snap("P1", "T1", 40, entry * 2.1)])
    assert [r["type"] for r in rows] == ["TAKE_PROFIT"] and pos.stop_price == entry
    assert pos.tokens == pytest.approx(pos.tokens_at_open * 0.5)
    _run(bot, [_snap("P1", "T1", 50, entry * 4.2)])
    assert pos.stage == 2 and pos.stop_price >= entry * 2
    _run(bot, [_snap("P1", "T1", 60, entry * 8.0)])
    assert pos.stop_price == pytest.approx(entry * 8.0 * 0.65)  # trailing
    closed = _run(bot, [_snap("P1", "T1", 70, entry * 5.0)])
    assert closed[0]["reason"] == "stop_after_tp2" and closed[0]["pnl_usd"] > 0


def test_a_rug_writes_off_the_rest_and_taints_the_creator(tmp_path: Path) -> None:
    bot = _opened(tmp_path)
    closed = _run(bot, [_snap("P1", "T1", 40, 0.9, liq=500.0)])
    assert closed[0]["reason"] == "rug" and closed[0]["pnl_pct"] == pytest.approx(-100.0)
    assert "C1" in bot.scams.wallets
    # The same creator's next coin is skipped.
    rows = _run(bot, _launch("P2", "T2", creator="C1"))
    assert rows[-1]["reason"] == "scam_tie"


def test_time_stop_and_smart_wallets_selling(tmp_path: Path) -> None:
    bot = _opened(tmp_path)
    assert _run(bot, [_snap("P1", "T1", 26 + 7 * 60, 1.05)])[0]["reason"] == "time_stop"

    bot = _opened(tmp_path)
    _run(bot, [_trades("P1", "T1", 60, [("A", "sell", 400)])])
    assert _run(bot, [_snap("P1", "T1", 61, 1.1)])[0]["reason"] == "smart_wallets_sold"


def test_daily_loss_limit_halts_new_buys(tmp_path: Path) -> None:
    bot = _opened(tmp_path, daily_loss_limit_pct=5)
    rows = _run(bot, [_snap("P1", "T1", 40, 0.9, liq=500.0)])  # rug: -$1,000 = -10%
    _run(bot, [_snap("P1", "T1", 41, 0.9, liq=500.0)])
    assert bot.halted_day == "2026-12-15"
    skipped = _run(bot, _launch("P3", "T3", creator="C9"))
    assert rows[0]["reason"] == "rug" and skipped[-1]["reason"] == "daily_loss_limit"


# -- books and feed --------------------------------------------------------------------------


def test_wallet_book_rejects_losers_and_bots() -> None:
    book = WalletBook(min_tokens=3, min_win_rate=0.5, win_multiple=1.5, max_tokens_per_day=40)
    for i in range(3):
        book.add_trades(
            f"t{i}",
            [
                {"wallet": "L", "kind": "buy", "usd": 100, "ts": "2026-12-15"},
                {"wallet": "L", "kind": "sell", "usd": 80, "ts": "2026-12-15"},
            ],
        )
    for i in range(50):
        book.add_trades(
            f"s{i}",
            [
                {"wallet": "S", "kind": "buy", "usd": 10, "ts": "2026-12-15"},
                {"wallet": "S", "kind": "sell", "usd": 30, "ts": "2026-12-15"},
            ],
        )
    assert not book.is_smart("L") and not book.is_smart("S") and not book.is_smart("nobody")
    assert book.stats("S").win_rate == 1.0  # a perfect record, but 50 coins a day is a bot


def test_scam_book_ties_insiders_not_ordinary_holders() -> None:
    book = ScamBook()
    book.note_safety(
        "T",
        {
            "creator": "C",
            "top_holders": [{"owner": "I", "insider": True}, {"owner": "H", "insider": False}],
        },
    )
    book.mark_rugged("T")
    assert book.wallets == {"C", "I"}
    assert book.is_tainted("U", {"creator": "X", "top_holders": [{"owner": "I"}]})
    assert not book.is_tainted("U", {"creator": "X", "top_holders": [{"owner": "H"}]})


def test_tail_reads_only_complete_new_lines_across_days(tmp_path: Path) -> None:
    (tmp_path / "2026-12-14.jsonl").write_text('{"n": 1}\n')
    tail = Tail(tmp_path)
    assert [e["n"] for e in tail.catch_up(None)] == [1]
    with (tmp_path / "2026-12-14.jsonl").open("a") as fh:
        fh.write('{"n": 2}\n{"n": 3')  # the last line is still being written
    assert [e["n"] for e in tail.poll()] == [2]
    with (tmp_path / "2026-12-14.jsonl").open("a") as fh:
        fh.write("}\n")
    (tmp_path / "2026-12-15.jsonl").write_text('{"n": 4}\n')
    assert [e["n"] for e in tail.poll()] == [3, 4]
    assert [e["n"] for e in read_events(tmp_path, "2026-12-15")] == [4]


def test_replay_cli_on_recorded_files(_isolated_data: Path, tmp_path: Path) -> None:
    folder = _isolated_data / "meme" / "recorder"
    folder.mkdir(parents=True)
    events = _history() + _launch() + [_snap("P1", "T1", 26, 1.0), _snap("P1", "T1", 40, 0.4)]
    (folder / "2026-12-15.jsonl").write_text("".join(json.dumps(e) + "\n" for e in events))
    r = CliRunner().invoke(
        app, ["meme", "moonbot", "replay", "--config", str(_resolved(tmp_path)), "--trades"]
    )
    assert r.exit_code == 0, r.output
    assert "closed T1 (stop)" in r.output and '"closed_trades": 1' in r.output


def test_a_zero_daily_limit_means_no_daily_stop(tmp_path: Path) -> None:
    bot = _opened(tmp_path, daily_loss_limit_pct=0)
    _run(bot, [_snap("P1", "T1", 40, 0.9, liq=500.0), _snap("P1", "T1", 41, 0.9, liq=500.0)])
    assert bot.halted_day is None
    opened = _run(bot, _launch("P3", "T3", creator="C9") + [_snap("P3", "T3", 26, 1.0)])
    assert [r["type"] for r in opened] == ["OPENED"]


def test_shipped_daily_stop_is_off_by_owner_choice() -> None:
    cfg = load_moonbot_file(SHIPPED)
    assert cfg.risk["daily_loss_limit_pct"].value == 0
    assert "daily_loss_limit_pct" not in unresolved(cfg)


def test_a_settings_version_change_archives_the_run(_isolated_data: Path, tmp_path: Path) -> None:
    state = _isolated_data / "state" / "moonbot.json"
    journal = _isolated_data / "logs" / "moonbot-events.jsonl"
    state.parent.mkdir(parents=True)
    journal.parent.mkdir(parents=True)
    state.write_text(json.dumps({"run_start": "2026-12-15T01:19:12+00:00", "version": 3}))
    journal.write_text('{"type":"OPENED"}\n')
    (_isolated_data / "meme" / "recorder").mkdir(parents=True)
    r = CliRunner().invoke(
        app,
        [
            "meme",
            "moonbot",
            "run",
            "--config",
            str(_resolved(tmp_path)),
            "--polls",
            "1",
            "--poll-s",
            "0",
        ],
    )
    assert r.exit_code == 0, r.output
    old = _isolated_data / "archive" / "moonbot" / "20261215T011912-v3"
    assert (old / "moonbot-events.jsonl").read_text() == '{"type":"OPENED"}\n'
    assert json.loads((old / "moonbot.json").read_text())["version"] == 3
    new = json.loads(state.read_text())
    assert new["version"] == 5 and new["run_start"] > "2026-12-15T01:19:12"
    assert not journal.exists() and "archived" in r.output


def test_early_buyers_who_dump_into_a_rug_are_flagged() -> None:
    book = ScamBook(early_min=15, min_dump_usd=500)
    created = "2026-12-15T00:00:00+00:00"
    book.note_trades(
        "T",
        created,
        [
            {"wallet": "EARLY", "kind": "buy", "usd": 100, "ts": "2026-12-15T00:05:00+00:00"},
            {"wallet": "LATE", "kind": "buy", "usd": 100, "ts": "2026-12-15T01:00:00+00:00"},
            {"wallet": "SMALL", "kind": "buy", "usd": 50, "ts": "2026-12-15T00:02:00+00:00"},
        ],
    )
    book.note_trades(
        "T",
        created,
        [
            {"wallet": "EARLY", "kind": "sell", "usd": 900, "ts": "2026-12-15T02:00:00+00:00"},
            {"wallet": "LATE", "kind": "sell", "usd": 900, "ts": "2026-12-15T02:00:00+00:00"},
            {"wallet": "SMALL", "kind": "sell", "usd": 60, "ts": "2026-12-15T02:00:00+00:00"},
        ],
    )
    assert book.wallets == set()  # nothing rugged yet
    book.mark_rugged("T")
    assert book.wallets == {"EARLY"} and book.counts() == {"early_dumper": 1}
    # A rug read that arrives after the rug flags its creator too.
    book.note_safety("T", {"creator": "C", "top_holders": []})
    assert book.reasons["C"] == {"creator"}


def test_the_recorder_rug_alert_taints_the_creator(tmp_path: Path) -> None:
    bot = _bot(tmp_path)
    _run(bot, _launch(hot=False))
    _run(
        bot,
        [
            {
                "type": "RUG_DETECTED",
                "ts": _t(30),
                "pool": "P1",
                "token": "T1",
                "reason": "liquidity_pulled",
            }
        ],
    )
    assert "C1" in bot.scams.wallets and bot.summary()["rugged_coins"] == 1
    assert bot.summary()["scam_wallet_reasons"] == {"creator": 1}
