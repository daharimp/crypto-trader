"""ADR-066: the meme coin data recorder parses free feeds and records, never trades."""

from __future__ import annotations

import ast
import gzip
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from trader.meme.recorder import EventLog, Recorder, load_settings
from trader.meme.sources import (
    RateLimiter,
    Sources,
    parse_new_pools,
    parse_pairs,
    parse_safety,
    parse_trades,
)
from trader.ops.health import check_meme_recorder

ROOT = Path(__file__).resolve().parents[2]
SETTINGS = ROOT / "configs" / "meme" / "recorder.yaml"
NOW = datetime(2026, 12, 14, 21, 0, tzinfo=UTC)
TOKEN = "4CCD7iFa3Qpzr8b7e1jw2jRYkwbXht879e6FYbUopW3h"
POOL = "4kbuYFCbsftCgZHprJQaqqvhQHSrM3KktLouqv1pgz8F"
SOL = "So11111111111111111111111111111111111111112"


def _gecko_pool(pool: str, token: str, created: datetime, reserve: str) -> dict[str, Any]:
    return {
        "id": f"solana_{pool}",
        "type": "pool",
        "attributes": {
            "address": pool,
            "name": "Elon Musk / SOL",
            "pool_created_at": created.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "base_token_price_usd": "0.0000136",
            "fdv_usd": "13508.6",
            "reserve_in_usd": reserve,
            "transactions": {"m5": {"buys": 68, "sells": 11}},
            "volume_usd": {"m5": "6143.09"},
        },
        "relationships": {
            "base_token": {"data": {"id": f"solana_{token}", "type": "token"}},
            "quote_token": {"data": {"id": f"solana_{SOL}", "type": "token"}},
            "dex": {"data": {"id": "pumpswap", "type": "dex"}},
        },
    }


def _dex_pair(token: str, pair: str, liq: float, price: str = "0.00001382") -> dict[str, Any]:
    return {
        "chainId": "solana",
        "dexId": "pumpswap",
        "pairAddress": pair,
        "baseToken": {"address": token},
        "priceUsd": price,
        "txns": {"m5": {"buys": 191, "sells": 36}, "h1": {"buys": 191, "sells": 36}},
        "volume": {"m5": 6143.09, "h1": 6143.09},
        "priceChange": {"m5": 22.18, "h1": 22.18},
        "liquidity": {"usd": liq},
        "fdv": 13828,
        "marketCap": 13828,
    }


RUG_REPORT = {
    "creator": "BQL7fBRCp5kX6bm89ZAS3n7Qmayri9pJsrFDz6ypFw66",
    "creatorBalance": 0,
    "token": {"mintAuthority": None, "freezeAuthority": None, "supply": 10**15},
    "knownAccounts": {POOL: {"name": "Pump Fun AMM", "type": "AMM"}},
    "markets": [{"pubkey": POOL, "lp": {"lpLockedPct": 0.0}}],
    "topHolders": [
        {"owner": POOL, "pct": 90.5, "insider": False},
        {"owner": "W1", "pct": 1.27, "insider": False},
        {"owner": "W2", "pct": 1.26, "insider": True},
    ],
    "totalHolders": 191,
    "totalLPProviders": 1,
    "totalMarketLiquidity": 24510.46,
    "graphInsidersDetected": 0,
    "insiderNetworks": None,
    "score_normalised": 52,
    "rugged": False,
    "risks": [{"name": "Large Amount of LP Unlocked", "level": "danger", "score": 10999}],
}


def _trade(tx: str, wallet: str, kind: str = "buy") -> dict[str, Any]:
    return {
        "attributes": {
            "tx_hash": tx,
            "block_number": 481550888,
            "block_timestamp": "2026-12-14T21:00:04Z",
            "tx_from_address": wallet,
            "kind": kind,
            "volume_in_usd": "12.5",
            "price_to_in_usd": "0.0000132",
            "price_from_in_usd": "56.55",
            "is_anomalous": False,
        }
    }


# -- parsers ---------------------------------------------------------------------------------


def test_parse_new_pools_keeps_the_research_fields() -> None:
    got = parse_new_pools({"data": [_gecko_pool(POOL, TOKEN, NOW, "24998.78")]})
    assert got == [
        {
            "pool": POOL,
            "token": TOKEN,
            "quote": SOL,
            "dex": "pumpswap",
            "name": "Elon Musk / SOL",
            "created_utc": "2026-12-14T21:00:00Z",
            "liquidity_usd": 24998.78,
            "fdv_usd": 13508.6,
            "price_usd": 0.0000136,
            "buys_m5": 68,
            "sells_m5": 11,
            "volume_m5_usd": 6143.09,
        }
    ]


def test_parsers_survive_empty_and_odd_answers() -> None:
    assert parse_new_pools(None) == [] and parse_new_pools({"data": [{"attributes": {}}]}) == []
    assert parse_pairs({"not": "a list"}) == {} and parse_pairs([{"baseToken": {}}]) == {}
    assert parse_trades({}) == []
    empty = parse_safety(None)
    assert empty["mint_authority_revoked"] is False and empty["top_holders"] == []


def test_parse_pairs_keeps_the_deepest_pair_per_token() -> None:
    got = parse_pairs([_dex_pair(TOKEN, "small", 100.0), _dex_pair(TOKEN, "deep", 25000.0)])
    assert got[TOKEN]["pair"] == "deep" and got[TOKEN]["liquidity_usd"] == 25000.0
    assert got[TOKEN]["buys_m5"] == 191 and got[TOKEN]["change_h1_pct"] == 22.18


def test_parse_pairs_keeps_free_social_signals() -> None:
    pair = _dex_pair(TOKEN, "deep", 25000.0)
    pair["info"] = {"websites": [{"url": "https://x.example"}], "socials": [{"type": "twitter"}]}
    pair["boosts"] = {"active": 2}
    got = parse_pairs([pair])[TOKEN]
    assert got["x_linked"] and got["website"] and got["boosts"] == 2
    bare = parse_pairs([_dex_pair(TOKEN, "deep", 25000.0)])[TOKEN]
    assert not bare["x_linked"] and not bare["website"] and bare["boosts"] == 0


def test_parse_safety_leaves_pool_accounts_out_of_holder_concentration() -> None:
    got = parse_safety(RUG_REPORT)
    assert got["mint_authority_revoked"] and got["freeze_authority_revoked"]
    # Reason: the pool's 90.5% is liquidity, not a holder; counting it would flag every coin.
    assert got["top10_pct_ex_pools"] == pytest.approx(2.53)
    assert [h["owner"] for h in got["top_holders"]] == ["W1", "W2"]
    assert got["top_holders"][1]["insider"] is True
    assert got["lp_locked_pct"] == 0.0 and got["risks"][0]["level"] == "danger"


def test_parse_trades_skips_anomalous_and_prices_the_meme_side() -> None:
    odd = _trade("t3", "W3")
    odd["attributes"]["is_anomalous"] = True
    got = parse_trades({"data": [_trade("t1", "W1"), _trade("t2", "W2", "sell"), odd]})
    assert [t["tx"] for t in got] == ["t1", "t2"]
    assert got[0]["price_usd"] == 0.0000132 and got[1]["price_usd"] == 56.55


def test_rate_limiter_spaces_calls_per_host() -> None:
    clock = [0.0]
    slept: list[float] = []

    def sleep(s: float) -> None:
        slept.append(s)
        clock[0] += s

    lim = RateLimiter({"gecko": 2.5}, clock=lambda: clock[0], sleep=sleep)
    lim.wait("gecko")
    clock[0] += 1.0
    lim.wait("gecko")
    lim.wait("dex")  # no gap configured
    assert slept == [pytest.approx(1.5)]


# -- recorder --------------------------------------------------------------------------------


class FakeFeeds:
    """Answers by URL; records every URL asked."""

    def __init__(self) -> None:
        self.urls: list[str] = []
        self.pools: list[dict[str, Any]] = []
        self.pairs: list[dict[str, Any]] = []
        self.trades: list[dict[str, Any]] = []
        self.down: set[str] = set()

    def get(self, url: str) -> Any:
        self.urls.append(url)
        for host in self.down:
            if host in url:
                raise OSError("feed down")
        if url.endswith("/new_pools?page=1"):
            return {"data": self.pools}
        if "dexscreener" in url:
            return self.pairs
        if "rugcheck" in url:
            return RUG_REPORT
        if url.endswith("/trades"):
            return {"data": self.trades}
        raise AssertionError(url)


def _recorder(tmp_path: Path, feeds: FakeFeeds) -> Recorder:
    settings = load_settings(SETTINGS)
    limiter = RateLimiter({}, sleep=lambda s: None)
    return Recorder(
        settings,
        Sources(limiter, get=feeds.get),
        tmp_path / "state" / "meme-recorder.json",
        EventLog(tmp_path / "meme" / "recorder"),
        say=lambda line: None,
    )


def test_shipped_settings_load_and_missing_values_fail_closed(tmp_path: Path) -> None:
    s = load_settings(SETTINGS)
    assert s.min_liquidity_usd > 0 and s.safety_at_min == sorted(s.safety_at_min)
    bad = tmp_path / "r.yaml"
    bad.write_text("new_pools_every_s: 60\n")
    with pytest.raises(ValidationError):
        load_settings(bad)


def test_recorder_tracks_liquid_new_pools_and_records_everything(tmp_path: Path) -> None:
    feeds = FakeFeeds()
    feeds.pools = [
        _gecko_pool(POOL, TOKEN, NOW, "24998.78"),
        _gecko_pool("thin", "thin-token", NOW, "50"),
        _gecko_pool("old", "old-token", NOW - timedelta(days=2), "90000"),
    ]
    feeds.pairs = [_dex_pair(TOKEN, POOL, 24998.78)]
    rec = _recorder(tmp_path, feeds)

    first = rec.run_once(NOW)
    assert [e["type"] for e in first] == ["POOL_SEEN", "SNAPSHOT"]
    assert list(rec.state["pools"]) == [POOL]

    later = NOW + timedelta(minutes=11)
    feeds.trades = [_trade("t1", "W1"), _trade("t2", "W2")]
    second = rec.run_once(later)
    kinds = [e["type"] for e in second]
    assert kinds == ["SNAPSHOT", "SAFETY", "TRADES"]
    safety = second[1]
    assert safety["check"] == 0 and safety["mint_authority_revoked"] is True
    # Reason: the 1-minute mark passed long ago and the 10-minute trades mark just passed, so
    # each ran once, and the next marks (30 min) are still ahead.
    assert rec.state["pools"][POOL]["safety_done"] == 1
    assert rec.state["pools"][POOL]["trades_done"] == 1

    feeds.trades = [_trade("t3", "W3"), _trade("t1", "W1")]
    third = rec.run_once(NOW + timedelta(minutes=31))
    trades = next(e for e in third if e["type"] == "TRADES")
    assert [t["tx"] for t in trades["trades"]] == ["t3"]  # t1 was recorded already

    day = tmp_path / "meme" / "recorder" / "2026-12-14.jsonl"
    lines = [json.loads(x) for x in day.read_text().splitlines()]
    assert len(lines) == len(first) + len(second) + len(third)
    assert all("ts" in x for x in lines)


def test_recorder_does_not_retrack_a_seen_pool_and_respects_capacity(tmp_path: Path) -> None:
    feeds = FakeFeeds()
    feeds.pools = [_gecko_pool(f"p{i}", f"t{i}", NOW, "20000") for i in range(3)]
    rec = _recorder(tmp_path, feeds)
    rec.s.max_tracked = 2
    rec.run_once(NOW)
    assert len(rec.state["pools"]) == 2 and rec.state["counts"]["skipped_full"] == 1
    again = rec.run_once(NOW + timedelta(minutes=2))
    assert not [e for e in again if e["type"] == "POOL_SEEN"]


def test_recorder_expires_pools_and_survives_restart(tmp_path: Path) -> None:
    feeds = FakeFeeds()
    feeds.pools = [_gecko_pool(POOL, TOKEN, NOW, "24998.78")]
    feeds.pairs = [_dex_pair(TOKEN, POOL, 30000.0)]
    _recorder(tmp_path, feeds).run_once(NOW)

    rec = _recorder(tmp_path, feeds)  # a restart loads the saved state
    assert list(rec.state["pools"]) == [POOL]
    assert rec.state["pools"][POOL]["peak_liquidity_usd"] == 30000.0
    done = rec.run_once(NOW + timedelta(hours=25))
    assert [e["type"] for e in done][:1] == ["POOL_DONE"] and rec.state["pools"] == {}
    assert done[0]["peak_liquidity_usd"] == 30000.0


def test_a_vanished_coin_is_recorded_as_missing(tmp_path: Path) -> None:
    feeds = FakeFeeds()
    feeds.pools = [_gecko_pool(POOL, TOKEN, NOW, "24998.78")]
    rec = _recorder(tmp_path, feeds)
    snaps = [e for e in rec.run_once(NOW) if e["type"] == "SNAPSHOT"]
    assert snaps == [{"type": "SNAPSHOT", "pool": POOL, "token": TOKEN, "missing": True}]


def test_a_down_feed_skips_its_job_and_the_loop_goes_on(tmp_path: Path) -> None:
    feeds = FakeFeeds()
    feeds.pools = [_gecko_pool(POOL, TOKEN, NOW, "24998.78")]
    rec = _recorder(tmp_path, feeds)
    feeds.down = {"geckoterminal"}
    assert rec.run_once(NOW) == []
    assert rec.state["failures"]["new_pools"] == 1 and rec.state["last_ok_utc"] is None
    feeds.down = set()
    assert rec.run_once(NOW + timedelta(minutes=1))
    assert rec.state["failures"]["new_pools"] == 0


def test_a_failed_fetch_names_the_http_status(tmp_path: Path) -> None:
    import urllib.error

    lines: list[str] = []
    feeds = FakeFeeds()
    rec = _recorder(tmp_path, feeds)
    rec.say = lines.append

    def limited(url: str) -> Any:
        raise urllib.error.HTTPError(url, 429, "Too Many Requests", None, None)  # type: ignore[arg-type]

    rec.src.get = limited
    rec.run_once(NOW)
    assert lines == ["[meme recorder] new_pools fetch failed (HTTPError 429), will retry"]


def test_event_log_gzips_finished_days(tmp_path: Path) -> None:
    log = EventLog(tmp_path)
    log.write(NOW, [{"type": "X"}])
    log.write(NOW + timedelta(days=1), [{"type": "Y"}])
    assert not (tmp_path / "2026-12-14.jsonl").exists()
    with gzip.open(tmp_path / "2026-12-14.jsonl.gz", "rt") as fh:
        assert json.loads(fh.readline())["type"] == "X"
    assert (tmp_path / "2026-12-15.jsonl").exists()


# -- health and safety -----------------------------------------------------------------------


def test_health_flags_a_quiet_or_missing_recorder(tmp_path: Path) -> None:
    state = tmp_path / "meme-recorder.json"
    assert check_meme_recorder(state, NOW)[0].severity == "warn"
    state.write_text(json.dumps({"last_ok_utc": (NOW - timedelta(minutes=5)).isoformat()}))
    assert check_meme_recorder(state, NOW) == []
    state.write_text(json.dumps({"last_ok_utc": (NOW - timedelta(hours=1)).isoformat()}))
    assert check_meme_recorder(state, NOW)[0].severity == "alert"
    state.write_text("{not json")
    assert check_meme_recorder(state, NOW)[0].key == "meme:state"


def test_meme_package_cannot_sign_send_or_hold_keys() -> None:
    """ADR-066: read-only. No wallet libraries, no keys, no environment reads, no POSTs."""
    banned_imports = ("solana", "solders", "nacl", "ccxt", "base58", "anchorpy")
    for f in (ROOT / "src" / "trader" / "meme").glob("*.py"):
        text = f.read_text()
        tree = ast.parse(text)
        for node in ast.walk(tree):
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                names = [a.name for a in node.names] + [getattr(node, "module", "") or ""]
                assert not any(n.split(".")[0] in banned_imports for n in names), f.name
            if isinstance(node, ast.Attribute):
                assert node.attr not in ("environ", "getenv"), f"{f.name}: reads environment"
        low = text.lower()
        for word in ("private", "keypair", "sign_", "send_transaction", 'method="post"'):
            assert word not in low, f"{f.name}: {word}"


def test_rug_scout_flags_a_pulled_pool_once_and_reads_it_again(tmp_path: Path) -> None:
    feeds = FakeFeeds()
    feeds.pools = [_gecko_pool(POOL, TOKEN, NOW, "30000")]
    feeds.pairs = [_dex_pair(TOKEN, POOL, 30000.0)]
    rec = _recorder(tmp_path, feeds)
    rec.run_once(NOW)
    feeds.pairs = [_dex_pair(TOKEN, POOL, 900.0)]  # liquidity pulled: 3% of its peak
    feeds.trades = [_trade("d1", "DUMPER", "sell")]
    got = rec.run_once(NOW + timedelta(minutes=2))
    rug = next(e for e in got if e["type"] == "RUG_DETECTED")
    assert rug["reason"] == "liquidity_pulled" and rug["peak_liquidity_usd"] == 30000.0
    after = [e for e in got if e.get("check") == "rug"]
    assert [e["type"] for e in after] == ["SAFETY", "TRADES"]
    assert after[1]["trades"][0]["wallet"] == "DUMPER"
    again = rec.run_once(NOW + timedelta(minutes=4))
    assert not [e for e in again if e["type"] == "RUG_DETECTED" or e.get("check") == "rug"]


def test_rug_scout_flags_a_vanished_pool_and_retries_failed_reads(tmp_path: Path) -> None:
    feeds = FakeFeeds()
    feeds.pools = [_gecko_pool(POOL, TOKEN, NOW, "30000")]
    feeds.pairs = [_dex_pair(TOKEN, POOL, 30000.0)]
    rec = _recorder(tmp_path, feeds)
    rec.run_once(NOW)
    feeds.pairs = []
    rec.run_once(NOW + timedelta(minutes=2))  # missing once: not yet a rug
    assert not rec.state["pools"][POOL].get("rug_utc")
    feeds.down = {"rugcheck"}
    got = rec.run_once(NOW + timedelta(minutes=4))
    assert next(e for e in got if e["type"] == "RUG_DETECTED")["reason"] == "vanished"
    assert rec.state["pools"][POOL]["rug_reads_left"] == 2  # RugCheck failed: try again
    feeds.down = set()
    rec.run_once(NOW + timedelta(minutes=6))
    assert rec.state["pools"][POOL]["rug_reads_left"] == 0


def test_a_rugged_pool_frees_its_tracking_slot_after_the_grace_period(tmp_path: Path) -> None:
    feeds = FakeFeeds()
    feeds.pools = [_gecko_pool(POOL, TOKEN, NOW, "30000")]
    feeds.pairs = [_dex_pair(TOKEN, POOL, 30000.0)]
    rec = _recorder(tmp_path, feeds)
    rec.run_once(NOW)
    feeds.pairs = [_dex_pair(TOKEN, POOL, 900.0)]
    rec.run_once(NOW + timedelta(minutes=2))  # rug seen, post-rug reads done
    rec.run_once(NOW + timedelta(minutes=20))
    assert POOL in rec.state["pools"]  # still inside the 30-minute grace period
    done = rec.run_once(NOW + timedelta(minutes=33))
    gone = next(e for e in done if e["type"] == "POOL_DONE")
    assert gone["reason"] == "rugged" and rec.state["pools"] == {}
