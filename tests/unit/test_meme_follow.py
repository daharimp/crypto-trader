"""ADR-085: wallet watch parsing and the wallet-follow paper lane."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import yaml
from typer.testing import CliRunner

from trader.cli.main import app
from trader.meme.follow import (
    FollowConfigUnresolvedError,
    FollowLane,
    follow_candidates,
    load_follow_params,
)
from trader.meme.wallets import ScamBook, WalletBook
from trader.meme.walletwatch import WSOL, WatchState, load_watch_settings, parse_transaction

ROOT = Path(__file__).resolve().parents[2]
FOLLOW = ROOT / "configs" / "meme" / "follow.yaml"
WATCH = ROOT / "configs" / "meme" / "watch.yaml"
T0 = datetime(2026, 12, 17, 6, 0, tzinfo=UTC)
W = "WinnerWallet111"


def _t(seconds: float) -> str:
    return (T0 + timedelta(seconds=seconds)).isoformat()


# -- transaction parsing -----------------------------------------------------------------------


def _tx(
    sol_pre: int, sol_post: int, tokens: dict[str, tuple[float, float]], err: Any = None
) -> dict:
    pre = [
        {"accountIndex": i + 1, "mint": m, "owner": W, "uiTokenAmount": {"uiAmountString": str(a)}}
        for i, (m, (a, _)) in enumerate(tokens.items())
    ]
    post = [
        {"accountIndex": i + 1, "mint": m, "owner": W, "uiTokenAmount": {"uiAmountString": str(b)}}
        for i, (m, (_, b)) in enumerate(tokens.items())
    ]
    return {
        "slot": 300000123,
        "meta": {
            "err": err,
            "preBalances": [sol_pre, 0],
            "postBalances": [sol_post, 0],
            "preTokenBalances": pre,
            "postTokenBalances": post,
        },
        "transaction": {"message": {"accountKeys": [{"pubkey": W}, {"pubkey": "Pool"}]}},
    }


def test_a_buy_and_a_sell_are_read_from_balance_changes() -> None:
    buy = parse_transaction(_tx(3_000_000_000, 2_000_000_000, {"MINT1": (0, 5000)}), W)
    assert buy == [{"mint": "MINT1", "side": "buy", "tokens": 5000.0, "sol": 1.0}]
    sell = parse_transaction(_tx(2_000_000_000, 4_500_000_000, {"MINT1": (5000, 0)}), W)
    assert sell == [{"mint": "MINT1", "side": "sell", "tokens": 5000.0, "sol": 2.5}]


def test_wrapped_sol_counts_as_sol() -> None:
    tx = _tx(2_000_000_000, 2_000_000_000, {WSOL: (1.5, 0.0), "MINT2": (0, 900)})
    assert parse_transaction(tx, W) == [
        {"mint": "MINT2", "side": "buy", "tokens": 900.0, "sol": 1.5}
    ]


def test_failed_transfers_and_multi_coin_swaps_are_not_followed() -> None:
    assert parse_transaction(_tx(3, 1, {"M": (0, 5)}, err={"x": 1}), W) == []
    airdrop = _tx(2_000_000_000, 1_999_995_000, {"M": (0, 5)})  # only the fee left
    assert parse_transaction(airdrop, W)[0]["sol"] < 0.001  # dust, the watch's min_sol drops it
    transfer_in = _tx(2_000_000_000, 2_000_000_000, {"M": (0, 5)})
    assert parse_transaction(transfer_in, W) == []
    two = _tx(3_000_000_000, 2_000_000_000, {"A": (0, 5), "B": (0, 7)})
    assert parse_transaction(two, W) == []
    assert parse_transaction(None, W) == []


def test_watch_state_follow_list_trades_and_prices(tmp_path: Path) -> None:
    s = load_watch_settings(WATCH).model_copy(update={"extra_wallets": ["KOL1"]})
    st = WatchState(s)
    listed = tmp_path / "list.json"
    listed.write_text(json.dumps({"wallets": [W, "KOL1"]}))
    assert st.load_followed(listed) and st.followed == ["KOL1", W]
    listed.write_text("{half")
    assert not st.load_followed(listed) and st.followed == ["KOL1", W]
    assert st.is_new("sig1") and not st.is_new("sig1")
    rows = st.on_transaction(W, "sig1", _tx(3_000_000_000, 2_000_000_000, {"M1": (0, 50)}), _t(0))
    assert rows[0]["type"] == "WALLET_TRADE" and rows[0]["slot"] == 300000123
    assert st.coins_to_price(_t(60)) == ["M1"]
    assert st.coins_to_price(_t(3700)) == []  # an hour after the buy it is no longer priced
    prices = st.on_prices({"M1": {"price_usd": 0.01, "liquidity_usd": 9000.0}, "M2": {}}, _t(5))
    assert [p["mint"] for p in prices] == ["M1"]


# -- settings ----------------------------------------------------------------------------------


def test_shipped_lane_values_are_the_owner_card() -> None:
    p = load_follow_params(FOLLOW)
    assert float(p.position_pct_of_equity) == 5 and p.max_open_positions == 5
    assert float(p.stop_loss_pct) == 30 and [float(x) for x in p.take_profit_xs] == [2, 3, 5]
    assert float(p.time_stop_min) == 30 and float(p.starting_balance_usd) == 10000


def test_a_tbd_value_fails_closed(tmp_path: Path) -> None:
    raw = yaml.safe_load(FOLLOW.read_text())
    raw["risk"]["stop_loss_pct"] = {"value": "TBD", "status": "proposed"}
    bad = tmp_path / "follow.yaml"
    bad.write_text(yaml.safe_dump(raw))
    with pytest.raises(FollowConfigUnresolvedError):
        load_follow_params(bad)


# -- the lane ----------------------------------------------------------------------------------


def _lane() -> FollowLane:
    return FollowLane(load_follow_params(FOLLOW))


def _buy(seconds: float, mint: str = "M1", wallet: str = W, sol: float = 1.0) -> dict:
    return {
        "type": "WALLET_TRADE",
        "ts": _t(seconds),
        "wallet": wallet,
        "mint": mint,
        "side": "buy",
        "tokens": 1000.0,
        "sol": sol,
    }


def _sell(seconds: float, mint: str = "M1", wallet: str = W) -> dict:
    return {**_buy(seconds, mint, wallet), "side": "sell"}


def _price(
    seconds: float, price: float, mint: str = "M1", liq: float = 1_000_000.0, age_min: float = 10
) -> dict:
    created = (T0 + timedelta(seconds=seconds) - timedelta(minutes=age_min)).timestamp() * 1000
    return {
        "type": "PRICE",
        "ts": _t(seconds),
        "mint": mint,
        "price_usd": price,
        "liquidity_usd": liq,
        "pair_created_ms": created,
    }


def _run(lane: FollowLane, events: list[dict]) -> list[dict]:
    return [r for e in events for r in lane.step(e)]


def test_it_buys_behind_the_wallet_after_the_latency_and_banks_thirds() -> None:
    lane = _lane()
    rows = _run(lane, [_buy(0), _price(1, 1.0)])
    assert rows == []  # one second is faster than any real copy trade
    rows = _run(lane, [_price(3, 1.0)])
    assert rows[0]["type"] == "OPENED" and rows[0]["usd"] == pytest.approx(500.0)
    rows = _run(lane, [_price(60, 2.2), _price(90, 3.3), _price(120, 5.5)])
    assert [r["step"] for r in rows if r["type"] == "TAKE_PROFIT"] == [1, 2, 3]
    closed = rows[-1]
    assert closed["reason"] == "ladder_done" and closed["pnl_usd"] > 500


def test_the_wallet_selling_sells_everything_on_the_next_price() -> None:
    lane = _lane()
    _run(lane, [_buy(0), _price(3, 1.0), _price(30, 1.4)])
    assert _run(lane, [_sell(40), _price(41, 1.5)]) == []  # still inside the latency
    closed = _run(lane, [_price(45, 1.5)])
    assert closed[0]["reason"] == "wallet_sold" and closed[0]["pnl_usd"] > 0


def test_stop_rug_and_time_stop() -> None:
    lane = _lane()
    _run(lane, [_buy(0), _price(3, 1.0)])
    assert _run(lane, [_price(20, 0.5)])[0]["reason"] == "stop"
    lane = _lane()
    _run(lane, [_buy(0), _price(3, 1.0)])
    rug = _run(lane, [_price(20, 0.9, liq=50_000.0)])
    assert rug[0]["reason"] == "rug" and rug[0]["pnl_usd"] < 0  # sold into what is left
    lane = _lane()
    _run(lane, [_buy(0), _price(3, 1.0)])
    assert _run(lane, [_price(1810, 1.2)])[0]["reason"] == "time_stop"


def test_late_small_and_crowded_buys_are_skipped() -> None:
    lane = _lane()
    rows = _run(lane, [_buy(0), _price(3, 1.0, age_min=500)])
    assert rows[0]["type"] == "SKIPPED" and rows[0]["reason"] == "not_early"
    assert _run(lane, [_buy(0, "M2", sol=0.05), _price(3, 1.0, "M2")]) == []
    lane = _lane()
    for i in range(5):
        _run(lane, [_buy(0, f"C{i}"), _price(3, 1.0, f"C{i}")])
    rows = _run(lane, [_buy(10, "C9"), _price(13, 1.0, "C9")])
    assert rows[0]["reason"] == "max_open_positions"


def test_a_wallet_that_keeps_losing_is_dropped() -> None:
    lane = _lane()
    for i in range(3):
        _run(lane, [_buy(i * 100, f"L{i}"), _price(i * 100 + 3, 1.0, f"L{i}")])
        _run(lane, [_price(i * 100 + 20, 0.4, f"L{i}")])
    assert W in lane.banned and lane.closed[-1]["wallet_dropped"] == W
    assert _run(lane, [_buy(400, "L9"), _price(403, 1.0, "L9")]) == []


def test_the_follow_list_keeps_rug_game_winners_but_not_creators() -> None:
    from trader.meme.follow import FollowFilters

    raw = yaml.safe_load(FOLLOW.read_text())["filters"]
    f = FollowFilters.model_validate(raw)
    book = WalletBook(3, 0.5, 1.5, 40)
    scams = ScamBook()
    for i in range(3):
        trades = [
            {"wallet": w, "kind": k, "usd": usd, "ts": "2026-12-16T10:00:00+00:00"}
            for w in ("GOOD", "DEV", "OLD")
            for k, usd in (("buy", 100), ("sell", 300))
        ]
        book.add_trades(f"coin{i}", trades)
    scams.reasons["DEV"] = {"creator"}
    scams.reasons["GOOD"] = {"early_dumper"}
    assert set(follow_candidates(book, scams, f, "2026-12-17", set())) == {"OLD", "GOOD"}
    assert follow_candidates(book, scams, f, "2026-12-30", set()) == []  # gone quiet
    assert "GOOD" not in follow_candidates(book, scams, f, "2026-12-17", {"GOOD"})


def test_follow_run_cli_on_watch_files(_isolated_data: Path) -> None:
    folder = _isolated_data / "meme" / "watch"
    folder.mkdir(parents=True)
    now = datetime.now(UTC)
    later = [
        {**_buy(0), "ts": (now + timedelta(seconds=5)).isoformat()},
        {
            **_price(0, 1.0),
            "ts": (now + timedelta(seconds=8)).isoformat(),
            # Reason: the pair's age must follow the wall clock like the ts does, or the
            # test turns into "not_early" two hours after T0.
            "pair_created_ms": (now - timedelta(minutes=10)).timestamp() * 1000,
        },
    ]
    (folder / f"{now.date().isoformat()}.jsonl").write_text(
        "".join(json.dumps(e) + "\n" for e in later)
    )
    r = CliRunner().invoke(
        app, ["meme", "follow", "run", "--config", str(FOLLOW), "--polls", "1", "--poll-s", "0"]
    )
    assert r.exit_code == 0, r.output
    summary = json.loads((_isolated_data / "state" / "follow-summary.json").read_text())
    assert len(summary["open"]) == 1
    r = CliRunner().invoke(app, ["meme", "follow", "status"])
    assert "1 open" in r.output


def test_follow_run_refuses_a_tbd_value(_isolated_data: Path, tmp_path: Path) -> None:
    raw = yaml.safe_load(FOLLOW.read_text())
    raw["risk"]["position_pct_of_equity"] = {"value": "TBD", "status": "proposed"}
    bad = tmp_path / "follow.yaml"
    bad.write_text(yaml.safe_dump(raw))
    r = CliRunner().invoke(app, ["meme", "follow", "run", "--config", str(bad), "--polls", "1"])
    assert r.exit_code == 3


# -- lag guards (2026-12-17: the first night fell ~25 minutes behind) ------------------------


def test_only_trade_like_logs_are_read() -> None:
    from trader.meme.walletwatch import looks_like_trade

    assert looks_like_trade(["Program log: Instruction: Buy", "Program x success"])
    assert looks_like_trade(["Program log: Instruction: SwapBaseIn"])
    assert looks_like_trade(["Program log: Instruction: SharedAccountsRoute"])
    assert not looks_like_trade(["Program log: Instruction: Transfer"])
    assert not looks_like_trade(["Program log: Instruction: CloseAccount"])
    assert not looks_like_trade(None)


def test_a_bot_like_wallet_is_muted_and_leaves_the_list(tmp_path: Path) -> None:
    s = load_watch_settings(WATCH).model_copy(
        update={"max_swaps_per_hour": 3, "extra_wallets": ["KOL1"]}
    )
    st = WatchState(s)
    listed = tmp_path / "list.json"
    listed.write_text(json.dumps({"wallets": [W, "BOT"]}))
    st.load_followed(listed)
    assert [st.note_swap("BOT", t) for t in (0, 10, 20, 30)] == [False, False, False, True]
    assert not st.note_swap(W, 0) and not st.note_swap(W, 4000)  # spread out: fine
    assert all(not st.note_swap("KOL1", t) for t in range(10))  # owner's wallets never muted
    assert st.load_followed(listed) and st.followed == ["KOL1", W]


def test_a_trade_keeps_its_lag_behind_the_chain() -> None:
    st = WatchState(load_watch_settings(WATCH))
    tx = {**_tx(3_000_000_000, 2_000_000_000, {"M1": (0, 50)}), "blockTime": T0.timestamp()}
    rows = st.on_transaction(W, "sig9", tx, _t(12))
    assert rows[0]["lag_s"] == pytest.approx(12.0)


def test_a_late_signal_is_not_copied() -> None:
    lane = _lane()
    assert _run(lane, [{**_buy(0), "lag_s": 600.0}, _price(3, 1.0)]) == []
    assert lane.summary()["late_signals_skipped"] == 1
    rows = _run(lane, [{**_buy(10, "M2"), "lag_s": 4.0}, _price(13, 1.0, "M2")])
    assert rows[0]["type"] == "OPENED"


def test_a_version_change_archives_the_run_and_starts_anew(
    _isolated_data: Path, tmp_path: Path
) -> None:
    state = _isolated_data / "state"
    state.mkdir(parents=True)
    (state / "follow.json").write_text(
        json.dumps({"run_start": "2026-12-17T06:59:34+00:00", "journaled_until": "", "version": 0})
    )
    (state / "follow-summary.json").write_text("{}")
    r = CliRunner().invoke(
        app, ["meme", "follow", "run", "--config", str(FOLLOW), "--polls", "1", "--poll-s", "0"]
    )
    assert r.exit_code == 0, r.output
    archived = _isolated_data / "archive" / "follow" / "20261217T065934-v0"
    assert (archived / "follow.json").exists() and (archived / "follow-summary.json").exists()
    fresh = json.loads((state / "follow.json").read_text())
    assert fresh["version"] == 1 and fresh["run_start"] > "2026-12-17T06:59:34"
