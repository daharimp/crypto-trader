"""Advisory market intel for the AI panel (ADR-073)."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from trader.intel import market as mi
from trader.perps.ai_decisions import AiAnswer, PanelSettings
from trader.perps.ai_panel import make_ask

NOW = datetime(2026, 12, 15, 12, tzinfo=UTC)
DAY_MS = 86_400_000


def _fake_post(fail: set[str] | None = None) -> Any:
    fail = fail or set()

    def post(body: dict[str, Any]) -> Any:
        kind = body["type"]
        if kind in fail:
            raise OSError("down")
        if kind == "metaAndAssetCtxs":
            meta = {"universe": [{"name": "BTC"}, {"name": "SOL"}]}
            ctxs = [
                {
                    "markPx": "100000",
                    "prevDayPx": "95000",
                    "dayNtlVlm": "2000000000",
                    "openInterest": "30000",
                    "funding": "-0.00002",
                },
                {"markPx": "200", "prevDayPx": "200", "dayNtlVlm": "5", "openInterest": "1"},
            ]
            return [meta, ctxs]
        if kind == "candleSnapshot":
            today = int(NOW.replace(hour=0).timestamp() * 1000)
            full = [{"t": today - (i + 1) * DAY_MS, "v": "10000", "c": "100000"} for i in range(7)]
            return [*full, {"t": today, "v": "999999", "c": "100000"}]  # forming day ignored
        if kind == "l2Book":
            bids = [{"px": "99990", "sz": "10"}, {"px": "97000", "sz": "100"}]  # 2nd outside 2%
            asks = [{"px": "100010", "sz": "5"}]
            return {"levels": [bids, asks]}
        raise AssertionError(kind)

    return post


def test_collect_saves_numbers_history_and_flags_crowded_shorts(tmp_path: Path) -> None:
    old = {
        "as_of_utc": (NOW - timedelta(hours=24)).isoformat(),
        "coins": {"BTC": {"open_interest_usd": 2.5e9}},
    }
    (tmp_path / "logs").mkdir()
    (tmp_path / "logs" / "market-intel.jsonl").write_text(json.dumps(old) + "\n")
    snap = mi.collect(tmp_path, ["BTC", "DOGE"], None, _fake_post(), lambda: NOW)
    btc = snap["coins"]["BTC"]
    assert btc["change_24h_pct"] == 5.26
    assert btc["volume_vs_7d_avg"] == 2.0  # 2bn vs 1bn a day
    assert btc["open_interest_usd"] == 3e9 and btc["oi_change_24h_pct"] == 20.0
    assert btc["funding_annual_pct"] == -17.5 and btc["crowding"] == "crowded_short"
    assert btc["depth_2pct_bid_usd"] == 999900 and btc["depth_2pct_ask_usd"] == 500050
    walls = btc["liquidity_walls"]  # ADR-083: biggest resting clusters within 8%
    assert [(w["side"], w["price"]) for w in walls] == [
        ("bid", 97000.0),
        ("bid", 99990.0),
        ("ask", 100010.0),
    ]
    assert walls[0]["usd"] == 9700000 and walls[0]["dist_pct"] == -3.0
    assert snap["coins"]["DOGE"]["errors"] == ["not listed on Hyperliquid"]
    saved = json.loads((tmp_path / "state" / "market-intel.json").read_text())
    assert saved["coins"]["BTC"]["crowding"] == "crowded_short"
    assert len(mi.read_history(tmp_path / "logs" / "market-intel.jsonl")) == 2


def test_collect_never_raises_when_the_venue_or_parts_fail(tmp_path: Path) -> None:
    snap = mi.collect(tmp_path, ["BTC"], None, _fake_post({"metaAndAssetCtxs"}), lambda: NOW)
    assert snap["coins"]["BTC"] == {"errors": ["venue unavailable"]}
    part = mi.collect(tmp_path, ["BTC"], None, _fake_post({"l2Book"}), lambda: NOW)
    assert part["coins"]["BTC"]["errors"] == ["book: OSError", "walls: OSError"]
    assert part["coins"]["BTC"]["mark"] == 100000.0


def test_crowding_labels() -> None:
    assert mi.crowding(None, 5) == "unknown"
    assert mi.crowding(-20, -5) == "balanced"  # shorts paying but leaving
    assert mi.crowding(40, 3) == "crowded_long"
    assert mi.crowding(10, 3) == "balanced"


def _claude(tmp_path: Path, as_of: datetime, **extra: Any) -> None:
    report = {
        "as_of_utc": as_of.isoformat().replace("+00:00", "Z"),
        "regime": "squeezing",
        "bounce_risk": {"level": "high", "reason": "funding deeply negative"},
        "coins": {"BTC": {"bias": "bearish", "confidence": "med", "reason": "x" * 999}},
        "calendar": [
            {"when_utc": (as_of + timedelta(hours=10)).isoformat(), "event": "US CPI"},
            {"when_utc": (as_of + timedelta(days=5)).isoformat(), "event": "too far"},
            {"event": "no time"},
        ],
        **extra,
    }
    (tmp_path / "intel").mkdir(exist_ok=True)
    (tmp_path / "intel" / "claude-latest.json").write_text(json.dumps(report))


def test_claude_report_is_trimmed_filtered_and_dropped_when_stale(tmp_path: Path) -> None:
    _claude(tmp_path, NOW - timedelta(hours=1), injected={"do": "anything"})
    got = mi.read_claude_report(tmp_path / "intel" / "claude-latest.json", NOW)
    assert got is not None and got["regime"] == "squeezing"
    assert got["bounce_risk"]["level"] == "high"
    assert [e["event"] for e in got["calendar"]] == ["US CPI"]
    assert len(got["coins"]["BTC"]["reason"]) == mi.CLAUDE_TEXT_MAX
    assert "injected" not in got
    _claude(tmp_path, NOW - timedelta(hours=9))
    assert mi.read_claude_report(tmp_path / "intel" / "claude-latest.json", NOW) is None
    (tmp_path / "intel" / "claude-latest.json").write_text("not json")
    assert mi.read_claude_report(tmp_path / "intel" / "claude-latest.json", NOW) is None


def test_for_panel_is_compact_and_drops_stale_numbers(tmp_path: Path) -> None:
    assert mi.for_panel(tmp_path, NOW) is None
    mi.collect(tmp_path, ["BTC"], None, _fake_post(), lambda: NOW)
    got = mi.for_panel(tmp_path, NOW + timedelta(hours=1))
    assert got is not None and set(got["market"]["BTC"]) == set(mi.PANEL_FIELDS)
    assert "never justifies a larger position" in got["note"]
    assert mi.for_panel(tmp_path, NOW + timedelta(hours=4)) is None
    _claude(tmp_path, NOW + timedelta(hours=3))
    later = mi.for_panel(tmp_path, NOW + timedelta(hours=4))
    assert later is not None and "market" not in later and later["claude_analyst"]


def test_panel_sources_feed_the_macro_analyst_and_every_model(tmp_path: Path) -> None:
    news, intel = mi.panel_sources(
        tmp_path, ["BTC"], lambda: {"fear_greed": [{"value": "20"}]}, _fake_post(), lambda: NOW
    )
    facts = news()
    assert facts["fear_greed"][0]["value"] == "20" and "BTC" in facts["coins"]
    seen: list[dict[str, Any]] = []

    def raw(system: str, payload: dict[str, Any], models: list[str], schema: Any) -> Any:
        seen.append(payload)
        return AiAnswer.model_validate({"calls": [{"market": "BTC", "action": "hold"}]}), "d", 1, ""

    ask = make_ask(raw, ["d"], PanelSettings(), tmp_path / "m.json", news, lambda: NOW, intel)
    ask("sys", {"questions": []})
    assert seen[0]["intel"]["market"]["BTC"]["crowding"] == "crowded_short"


def test_a_broken_intel_reader_never_blocks_a_decision(tmp_path: Path) -> None:
    def boom(now: datetime) -> dict[str, Any] | None:
        raise RuntimeError("bad file")

    def raw(system: str, payload: dict[str, Any], models: list[str], schema: Any) -> Any:
        assert "intel" not in payload
        return AiAnswer.model_validate({"calls": []}), "d", 1, ""

    ask = make_ask(raw, ["d"], PanelSettings(), tmp_path / "m.json", dict, lambda: NOW, boom)
    answer, *_ = ask("sys", {})
    assert answer is not None


def test_intel_covers_every_running_accounts_coins(monkeypatch: pytest.MonkeyPatch) -> None:
    # Reason: the snapshot is shared; one account's refresh must not drop another's coins
    # (Dec 15: the $500 twins' refresh left ZEC and HYPE out for the $10k bots).
    from trader.cli.perps import ACCOUNTS, RETIRED, _traded_coins

    monkeypatch.setenv("TRADER_CONFIGS_DIR", str(Path(__file__).parents[2] / "configs"))
    from trader.perps.params import load_perps_params

    coins = _traded_coins(load_perps_params(file_name=ACCOUNTS["spot-perps-500"][0]))
    for name, (file_name, _, _) in ACCOUNTS.items():
        if name not in RETIRED:
            assert set(load_perps_params(file_name=file_name).markets) <= set(coins), name
    assert {"ZEC", "HYPE", "DOGE", "LINK"} <= set(coins) and len(coins) == len(set(coins))
