"""The owner's AI mode switch (ADR-106): rules, exits, full. Offline; TEST FIXTURE values."""

from __future__ import annotations

import dataclasses
import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal as D
from pathlib import Path
from typing import Any

import pytest

from tests.conftest import SHIPPED_CONFIGS
from tests.perps_support import T0, fixture_params
from tests.unit.test_perps_ai_decisions import LADDER, M
from tests.unit.test_perps_session import DOWN, Feed, _session
from tests.unit.test_telegram import OWNER, Fake, _client
from trader.perps import ai_authority as auth
from trader.perps import ai_decisions as ai
from trader.perps import ai_mode as mode
from trader.perps import approvals as ap
from trader.perps.math import PerpSide
from trader.perps.params import load_perps_params
from trader.perps.session import NOTIFY, describe, read_status
from trader.perps.simulator import PaperPerpsAccount
from trader.session.telegram import handle_update

COPY_STEM = "perps-main-rules"


@pytest.fixture(autouse=True)
def _wall(monkeypatch: pytest.MonkeyPatch) -> None:
    # Reason: these runs live in January 2026, so the guard must not read today's clock.
    monkeypatch.setattr(auth, "_wall", lambda: T0, raising=False)


def _acct(decisions: str | None = "act", authority: str | None = "full") -> PaperPerpsAccount:
    p = fixture_params(**LADDER)
    p = dataclasses.replace(p, ai_decisions=decisions, ai_authority=authority)
    a = PaperPerpsAccount.start(p, T0)
    assert a.open("SOL", PerpSide.LONG, M, T0).approved
    a.events.clear()
    return a


def _runs(a: PaperPerpsAccount) -> tuple[str | None, str | None]:
    return a.params.ai_decisions, a.params.ai_authority


def _copy(tmp: Path, equity: str, bar: str = "b1") -> None:
    meta = {"equity_usd": equity, "last_bar": bar}
    (tmp / f"{COPY_STEM}.json").write_text(json.dumps({"meta": meta}))


def _msg(text: str, chat: str = OWNER) -> dict[str, Any]:
    return {"update_id": 1, "message": {"chat": {"id": int(chat)}, "text": text}}


REVOKED = {"own_start": "10000", "shadow_start": "10000", "since": T0.isoformat(),
           "revoked": True, "revoked_at": T0.isoformat(), "to": "act"}  # fmt: skip


# --- taking up a choice ----------------------------------------------------------------------


def test_without_a_choice_nothing_changes(tmp_path: Path) -> None:
    for decisions, authority in (("act", "full"), ("act", None), ("shadow", None)):
        a = _acct(decisions, authority)
        meta: dict[str, Any] = {"ai_authority": dict(REVOKED)}
        before, params = json.dumps(meta), a.params
        mode.sync(a, meta, "main", tmp_path, T0)
        assert a.params == params and json.dumps(meta) == before and a.events == []


@pytest.mark.parametrize(
    ("chosen", "runs"),
    [
        ("rules", ("shadow", None)),
        ("limited", ("act", None)),
        ("exits", ("act", "exits")),
        ("full", ("act", "full")),
    ],
)
def test_a_choice_is_applied_saved_and_journaled_once(
    tmp_path: Path, chosen: str, runs: tuple[str, str | None]
) -> None:
    default = "full" if chosen == "limited" else None
    a, meta = _acct(authority=default), {"ai_authority": {"own_start": "1", "shadow_start": "1"}}
    assert mode.write_choice(tmp_path, "spot-perps", chosen, T0)
    mode.sync(a, meta, "spot-perps", tmp_path, T0)
    assert _runs(a) == runs and meta["ai_authority"] == {}  # new baseline to come
    assert meta["ai_mode"]["mode"] == chosen  # type: ignore[index]
    (e,) = a.events
    assert (e["event"], e["old"], e["new"], e["who"]) == (
        "AI_MODE_CHANGED", default or "limited", chosen, "owner"
    )  # fmt: skip
    assert "at_utc" in e and chosen in describe(e) and "AI_MODE_CHANGED" in NOTIFY
    # A restart loads the config again; the saved choice still rules, even if the file is lost.
    (tmp_path / "settings" / "spot-perps.json").unlink()
    b = _acct(authority=default)
    mode.sync(b, meta, "spot-perps", tmp_path, T0)
    assert _runs(b) == runs and b.events == []


def test_the_same_mode_again_keeps_the_comparison(tmp_path: Path) -> None:
    rec = {"own_start": "9000", "shadow_start": "10000"}
    a, meta = _acct(), {"ai_authority": dict(rec)}
    mode.write_choice(tmp_path, "main", "full", T0)
    mode.sync(a, meta, "main", tmp_path, T0)
    assert meta["ai_authority"] == rec and a.events == [] and _runs(a) == ("act", "full")


def test_no_new_bar_takes_up_no_command_but_keeps_the_saved_one(tmp_path: Path) -> None:
    a, meta = _acct(), {"ai_mode": {"mode": "exits", "id": "x"}}
    mode.write_choice(tmp_path, "main", "rules", T0)
    mode.sync(a, meta, "main", tmp_path, T0, take_new=False)
    assert _runs(a) == ("act", "exits") and meta["ai_mode"]["id"] == "x"


def test_bad_files_and_rules_only_copies_change_nothing(tmp_path: Path) -> None:
    f = tmp_path / "settings" / "main.json"
    f.parent.mkdir()
    for bad in ("{", "[]", '{"ai": "full"}', '{"ai": {"mode": "yolo", "id": "1", "at": "x"}}',
                '{"ai": {"mode": "full", "at": "x"}}', '{"ai": {"mode": ["full"], "id": "1", "at": "x"}}'):  # fmt: skip  # noqa: E501
        f.write_text(bad)
        a = _acct(authority=None)
        mode.sync(a, {}, "main", tmp_path, T0)
        assert _runs(a) == ("act", None), bad
    # Even a planted file cannot switch the AI on in a copy.
    good = {"ai": {"mode": "full", "id": "1", "at": "x"}}
    (tmp_path / "settings" / "main-rules.json").write_text(json.dumps(good))
    f.write_text(json.dumps(good))
    for name in ("main-rules", "main"):
        a, meta = _acct(None, None), {}
        mode.sync(a, meta, name, tmp_path, T0)
        assert _runs(a) == (None, None) and meta == {}
    assert not mode.write_choice(tmp_path, "main-rules", "full", T0)
    assert not mode.write_choice(tmp_path, "main", "yolo", T0)


# --- the 5-point guard -----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("chosen", "to", "after"),
    [
        ("full", "act", ("act", None)),
        ("exits", "shadow", ("shadow", None)),
        ("limited", "shadow", ("shadow", None)),
    ],
)
def test_only_a_new_command_lifts_a_pull_back(
    tmp_path: Path, chosen: str, to: str, after: tuple[str, str | None]
) -> None:
    root = tmp_path / "approvals"
    a, meta = _acct(authority=None), {"equity_usd": "10000", "last_bar": "b1"}

    def cycle() -> None:
        mode.sync(a, meta, "main", root, T0)
        auth.guard(a, meta, "main", tmp_path, T0)

    mode.write_choice(root, "main", chosen, T0)
    _copy(tmp_path, "10000", bar="b0")
    cycle()
    assert "own_start" not in meta["ai_authority"]  # type: ignore[operator]
    _copy(tmp_path, "10000")
    cycle()
    assert meta["ai_authority"]["own_start"] == "10000"  # type: ignore[index]
    meta["equity_usd"] = "9400"
    cycle()
    assert _runs(a) == after
    e = a.events[-1]
    assert e["event"] == "AI_AUTHORITY_REVOKED" and e["ai_now"] == to
    assert "AI_AUTHORITY_REVOKED" in NOTIFY and f"/ai main {chosen}" in describe(e)
    cycle()  # the stored choice stays, the pull-back too
    assert _runs(a) == after and a.events[-1] is e
    st = mode.status(a.params, meta, "main", tmp_path, asks=True)
    assert st["before"] == chosen and st["gap_pts"] == "-6.0"
    assert f"turn back on with /ai main {chosen}" in mode.line(st)
    mode.write_choice(root, "main", chosen, T0 + timedelta(minutes=1))
    cycle()
    assert _runs(a) == ("act", None if chosen == "limited" else chosen)
    assert meta["ai_authority"]["own_start"] == "9400"  # type: ignore[index]
    assert [x["event"] for x in a.events[-2:]] == ["AI_MODE_CHANGED", "AI_AUTHORITY_BASELINE"]


# --- the choice shipped in configs/ai_modes.yaml (UD-51) --------------------------------------

SHIPPED = SHIPPED_CONFIGS / "ai_modes.yaml"
NOW = datetime(2026, 12, 29, 4, 0, tzinfo=UTC)


def test_the_shipped_file_holds_ud_51_for_main_and_degen_only() -> None:
    got = {a: mode.read_shipped(SHIPPED, a) for a in (*mode.ACCOUNTS, "main-rules", "degen-rules")}
    assert {a for a, c in got.items() if c} == {"main", "degen"}
    for c in (got["main"], got["degen"]):
        assert c is not None and (c["mode"], c["ref"]) == ("full", "UD-51")
        assert c["at"] == "2026-12-29T01:39:36+00:00"


def test_the_shipped_choice_applies_once_and_a_later_pull_back_sticks(tmp_path: Path) -> None:
    root = tmp_path / "approvals"
    meta: dict[str, Any] = {
        "equity_usd": "9000", "last_bar": "b1", "ai_authority": dict(REVOKED)
    }  # fmt: skip
    _copy(tmp_path, "9900")

    def cycle(a: PaperPerpsAccount) -> list[str]:
        a.events.clear()
        mode.sync(a, meta, "main", root, NOW, config=SHIPPED)
        auth.guard(a, meta, "main", tmp_path, NOW)
        return [e["event"] for e in a.events]

    a = _acct()
    assert cycle(a) == ["AI_MODE_CHANGED", "AI_AUTHORITY_BASELINE"]
    e = a.events[0]
    assert (e["old"], e["new"], e["who"], e["ref"]) == ("limited", "full", "owner", "UD-51")
    assert "was limited, pulled back" in describe(e)
    assert _runs(a) == ("act", "full") and meta["ai_authority"]["own_start"] == "9000"
    a = _acct()  # a restart
    assert cycle(a) == [] and _runs(a) == ("act", "full")

    meta["equity_usd"] = "8400"
    assert cycle(a) == ["AI_AUTHORITY_REVOKED"] and _runs(a) == ("act", None)
    for again in (a, _acct(), _acct()):  # the next cycle and two restarts: still pulled back
        assert cycle(again) == [] and _runs(again) == ("act", None)
    # The same mode by hand turns it back on, twice over.
    for i in (1, 2):
        mode.write_choice(root, "main", "full", NOW + timedelta(minutes=i))
        assert cycle(a) == ["AI_MODE_CHANGED", "AI_AUTHORITY_BASELINE"]
        assert _runs(a) == ("act", "full") and a.events[0]["ref"] == "telegram"
        meta["equity_usd"] = str(D(meta["equity_usd"]) * D("0.9"))
        assert cycle(a) == ["AI_AUTHORITY_REVOKED"]
    # Losing the Telegram file does not bring the older shipped choice back.
    (root / "settings" / "main.json").unlink()
    a = _acct()
    assert cycle(a) == [] and _runs(a) == ("act", None)


def test_a_telegram_command_sent_before_the_first_cycle_wins(tmp_path: Path) -> None:
    mode.write_choice(tmp_path, "degen", "rules", NOW)
    a, meta = _acct(), {}
    for _ in range(2):
        mode.sync(a, meta, "degen", tmp_path, NOW, config=SHIPPED)
        assert _runs(a) == ("shadow", None)
    assert [e["new"] for e in a.events] == ["rules"]


def test_a_bad_or_missing_shipped_file_and_other_accounts_change_nothing(tmp_path: Path) -> None:
    f = tmp_path / "ai_modes.yaml"
    good = "mode: full, ref: UD-1, approved_by: owner, approved_at: '2026-12-29T01:00:00+00:00'"
    cases = [None, "", "[", "accounts: 3", "accounts: {main: full}"] + [
        "accounts: {main: {" + good.replace(*swap) + "}}"
        for swap in (("full", "yolo"), ("owner", "someone"), ("+00:00", ""), ("ref: UD-1, ", ""),
                     ("mode: full", "mode: [full]"), ("2026-12-29T01:00:00+00:00", "soon"))
    ]  # fmt: skip
    for text in cases:
        if text is not None:
            f.write_text(text)
        a, meta = _acct(), {"ai_authority": dict(REVOKED)}
        mode.sync(a, meta, "main", tmp_path, NOW, config=f)
        assert "ai_mode" not in meta and a.events == [], text
    for name in ("main-hybrid", "spot-perps", "main-500", "degen-500", "spot-perps-500"):
        a, meta = _acct(), {}
        mode.sync(a, meta, name, tmp_path, NOW, config=SHIPPED)
        assert meta == {} and a.events == []
    copy, meta = _acct(None, None), {}
    mode.sync(copy, meta, "main-rules", tmp_path, NOW, config=SHIPPED)
    assert _runs(copy) == (None, None) and meta == {}


# --- a command sent before the pull-back ------------------------------------------------------


def _race(
    tmp: Path, monkeypatch: Any, running: str, asked: str, delay_s: int = 40
) -> tuple[PaperPerpsAccount, dict[str, Any], Path]:
    """The owner sends ``asked`` while the model answers; the same cycle then pulls back."""
    root, start = tmp / "approvals", T0
    a = _acct(authority="full" if running == "full" else None)
    rec = {"own_start": "10000", "shadow_start": "10000"}
    meta: dict[str, Any] = {"equity_usd": "9000", "last_bar": "b1", "ai_authority": rec}
    if running == "exits":
        meta["ai_mode"] = {"mode": "exits", "id": "x", "at": T0.isoformat()}
    mode.sync(a, meta, "main", root, start)
    mode.write_choice(root, "main", asked, start + timedelta(seconds=delay_s))
    _copy(tmp, "10000")
    # The cycle's event time is its start; the pull-back really happens 90 seconds later.
    monkeypatch.setattr(auth, "_wall", lambda: start + timedelta(seconds=90))
    auth.guard(a, meta, "main", tmp, start)
    assert meta["ai_authority"]["revoked"]
    return a, meta, root


@pytest.mark.parametrize(
    ("running", "asked", "after", "now"),
    [
        ("full", "full", ("act", None), "limited"),
        ("limited", "full", ("shadow", None), "rules"),
        ("limited", "exits", ("shadow", None), "rules"),
        ("exits", "limited", ("shadow", None), "rules"),
    ],
)
def test_a_command_older_than_the_pull_back_never_lifts_it(
    tmp_path: Path, monkeypatch: Any, running: str, asked: str,
    after: tuple[str, str | None], now: str,
) -> None:  # fmt: skip
    a, meta, root = _race(tmp_path, monkeypatch, running, asked)
    config = _acct(authority="full" if running == "full" else None).params

    def shown() -> str:
        waiting = mode.pending(meta, "main", root, None)
        st = mode.status(config, meta, "main", tmp_path, True, waiting and waiting["mode"])
        mode.publish(root, st)
        return mode.overview(root).splitlines()[0]

    # /ai tells the truth both before and after the bot has seen the old command.
    told = f"main: AI mode {now}"
    assert shown().startswith(told) and "asked" not in shown()
    assert f"turn back on with /ai main {running}" in shown()
    a.events.clear()
    for bar in range(3):  # the next bars, the last ones after a restart
        if bar == 2:
            a = _acct(authority="full" if running == "full" else None)
        mode.sync(a, meta, "main", root, T0 + timedelta(hours=4 * (bar + 1)))
        auth.guard(a, meta, "main", tmp_path, T0)
        assert _runs(a) == after
        assert [e["event"] for e in a.events] == (["AI_MODE_COMMAND_OUTDATED"] if bar < 2 else [])
    assert meta["ai_authority"]["revoked"] and saved(meta, config) == now
    assert shown().startswith(told) and "asked" not in shown()
    assert f"turn back on with /ai main {running}" in shown()
    # A command sent after it does lift it.
    mode.write_choice(root, "main", "full", T0 + timedelta(minutes=5))
    mode.sync(a, meta, "main", root, T0 + timedelta(hours=20))
    assert _runs(a) == ("act", "full") and meta["ai_authority"] == {}


def saved(meta: dict[str, Any], config: Any) -> str:
    return mode.saved_mode({**meta, "settings": {
        "ai_decisions": config.ai_decisions, "ai_authority": config.ai_authority}})  # fmt: skip


@pytest.mark.parametrize(
    ("running", "asked", "after"),
    [
        ("full", "rules", ("shadow", None)),
        ("full", "exits", ("act", "exits")),
        ("full", "limited", ("act", None)),
        ("exits", "rules", ("shadow", None)),
        ("limited", "rules", ("shadow", None)),
    ],
)
def test_an_older_command_that_restricts_the_ai_still_counts(
    tmp_path: Path, monkeypatch: Any, running: str, asked: str, after: tuple[str, str | None]
) -> None:
    a, meta, root = _race(tmp_path, monkeypatch, running, asked)
    waiting = mode.pending(meta, "main", root, None)
    assert waiting is not None and waiting["mode"] == asked
    a.events.clear()
    for _ in range(2):
        mode.sync(a, meta, "main", root, T0 + timedelta(hours=4))
        assert _runs(a) == after and [e["event"] for e in a.events] == ["AI_MODE_CHANGED"]


def test_the_same_instant_counts_as_older(tmp_path: Path, monkeypatch: Any) -> None:
    a, meta, root = _race(tmp_path, monkeypatch, "full", "full", delay_s=90)
    mode.sync(a, meta, "main", root, T0)
    assert meta["ai_authority"]["revoked"] and "mode" not in meta["ai_mode"]


def test_a_shipped_choice_older_than_the_pull_back_never_lifts_it(tmp_path: Path) -> None:
    rec = {**REVOKED, "revoked_at": "2026-12-29T01:39:36+00:00"}
    a, meta = _acct(), {"ai_authority": rec}
    for _ in range(2):
        mode.sync(a, meta, "main", tmp_path, NOW, config=SHIPPED)
    assert meta["ai_authority"]["revoked"]
    assert [e["event"] for e in a.events] == ["AI_MODE_COMMAND_OUTDATED"]


@pytest.mark.parametrize("name", ["main", "degen"])
def test_ud_51_lifts_the_december_18_pull_backs(name: str, tmp_path: Path) -> None:
    # As saved on the server on 2026-12-29; degen's record predates the ``to`` key.
    at = {"main": "2026-12-18T20:02:22.904847+00:00", "degen": "2026-12-18T01:02:35.717164+00:00"}
    rec = {**REVOKED, "revoked_at": at[name]}
    if name == "degen":
        del rec["to"]
    a, meta = _acct(), {"ai_authority": rec}
    mode.sync(a, meta, name, tmp_path, NOW, config=SHIPPED)
    assert _runs(a) == ("act", "full") and meta["ai_authority"] == {}
    assert a.events[-1]["ref"] == "UD-51"


def test_a_newer_shipped_choice_is_not_undone_by_an_older_telegram_one(tmp_path: Path) -> None:
    mode.write_choice(tmp_path, "main", "rules", T0)
    a, meta = _acct(), {}
    for _ in range(3):
        mode.sync(a, meta, "main", tmp_path, NOW, config=SHIPPED)
        assert _runs(a) == ("act", "full")


def test_telegram_stores_when_the_owner_sent_it_not_when_it_was_read(tmp_path: Path) -> None:
    def stored(date: object) -> datetime:
        msg = _msg("/ai main full")
        msg["message"]["date"] = date
        handle_update(_client(Fake()), msg, tmp_path, list)
        return datetime.fromisoformat(mode.read_choice(tmp_path, "main")["at"])  # type: ignore[index]

    assert stored(int(NOW.timestamp()) - 86400 * 30) == NOW - timedelta(days=30)
    for odd in (None, "soon", 10**18, True):  # unusable or in the future: the time it is read
        assert abs(stored(odd) - datetime.now(UTC)) < timedelta(minutes=1)


# --- what exits may do -----------------------------------------------------------------------


def _exits_questions(a: PaperPerpsAccount) -> list[ai.Question]:
    targets = {"SOL": PerpSide.LONG, "ETH": PerpSide.SHORT}
    return ai.questions(a, targets, M, D(1), T0, act_from_r=D(1), exits=True)


def test_exits_asks_every_bar_and_never_about_a_re_entry() -> None:
    a = _acct(authority="exits")
    assert [(q.kind, q.may_act) for q in _exits_questions(a)] == [
        ("position", True), ("entry", True)
    ]  # fmt: skip
    a.won_today, a.stopped_today = {"ETH"}, {"ETH"}
    assert [q.kind for q in _exits_questions(a)] == ["position"]
    limited = ai.questions(a, {"SOL": PerpSide.LONG, "ETH": PerpSide.SHORT}, M, D(1), T0)
    assert [q.kind for q in limited] == ["position", "reentry"]


def _answer(**call: Any) -> ai.AiAnswer:
    return ai.AiAnswer.model_validate({"calls": [call]})


def test_exits_closes_a_loser_but_refuses_open_enter_and_a_wider_stop() -> None:
    a = _acct(authority="exits")
    ok = {m: {"long": "ok", "short": "ok"} for m in M}
    steer: dict[str, PerpSide] = {}
    for q, call in (
        (ai.Question("ETH", "entry", PerpSide.SHORT), {"action": "open", "side": "long"}),
        (ai.Question("ETH", "flat", PerpSide.LONG), {"action": "open", "side": "long"}),
        (ai.Question("ETH", "reentry", PerpSide.SHORT), {"action": "enter"}),
    ):
        ai.apply(a, _answer(market="ETH", **call), [q], M, T0, T0, "act", "m", steer, ok)
        assert "not allowed" in a.events[-1]["refused"]
    qs = _exits_questions(a)
    stop = a.stop_price(a.positions["SOL"])
    assert stop is not None and steer == {}
    wider = _answer(market="SOL", action="tighten_stop", stop_price=str(stop * D("0.9")))
    ai.apply(a, wider, qs, M, T0, T0, "act", "m")
    assert "not tighter" in a.events[-1]["refused"]
    assert a.stop_price(a.positions["SOL"]) == stop
    losing = {**M, "SOL": M["SOL"] * D("0.99")}
    ai.apply(a, _answer(market="SOL", action="close"), qs, losing, T0, T0, "act", "m")
    assert "SOL" not in a.positions and a.events[-1]["applied"] is True


def test_exits_drops_a_side_the_ai_chose_in_full() -> None:
    a = _acct(authority="exits")
    meta: dict[str, Any] = {"ai_steer": {"SOL": {"side": "long", "opened": True}}}
    targets: dict[str, PerpSide | None] = {"SOL": PerpSide.SHORT}
    assert auth.apply_steer(a, meta, targets, T0) == set()
    assert targets["SOL"] == PerpSide.SHORT and "ai_steer" not in meta


def test_the_prompt_states_the_modes_real_limits() -> None:
    def said(authority: str | None) -> str | None:
        a = _acct(authority=authority)
        return ai.payload(a, [], M, {}, {}, 6, "4h", T0).get("your_authority")

    assert said("exits") == auth.EXITS_PROMPT and "may NOT open" in auth.EXITS_PROMPT
    assert said("full") == auth.PROMPT and said(None) is None


@pytest.mark.parametrize("name", mode.ACCOUNTS)
def test_every_account_keeps_its_risk_settings_and_a_stop_in_every_mode(
    name: str, tmp_path: Path
) -> None:
    from trader.cli.perps import ACCOUNTS

    p = load_perps_params(SHIPPED_CONFIGS, ACCOUNTS[name][0])
    for m in mode.MODES:
        # Reason: whole contracts need more than $500 at these fixture prices.
        a = PaperPerpsAccount.start(dataclasses.replace(p, contract_sizes=None), T0)
        base, meta = a.params, {}
        mode.write_choice(tmp_path, name, m, T0)
        mode.sync(a, meta, name, tmp_path, T0)
        same = {"ai_decisions": base.ai_decisions, "ai_authority": base.ai_authority}
        assert dataclasses.replace(a.params, **same) == base
        prices = {x: D(100) for x in a.params.markets}
        a.daily_moves = {x: D("0.03") for x in prices}
        a.confidence = {x: D("0.5") for x in prices}
        assert a.open("BTC", PerpSide.LONG, prices, T0).approved
        stop = a.stop_price(a.positions["BTC"])
        assert stop is not None and 0 < stop < 100


# --- a whole session -------------------------------------------------------------------------


def test_a_session_switches_at_its_next_bar_and_saves_the_mode(tmp_path: Path) -> None:
    seen: list[dict[str, Any]] = []

    def ask(system: str, body: dict[str, Any]) -> tuple[ai.AiAnswer, str, int, str]:
        seen.append(body)
        return ai.AiAnswer(), "m", 1, ""

    p = dataclasses.replace(fixture_params(**LADDER), ai_decisions="act", ai_authority="full")
    cfg = ai.AiTradeDecisions(daily_call_budget={"main": 50})
    root = tmp_path / "approvals"
    feed = Feed(DOWN)
    s, sent = _session(tmp_path, feed, params=p, ai_ask=ask, ai_cfg=cfg, ai_mode_root=root)
    s.cycle(feed.now())
    assert "FULL" in seen[-1]["your_authority"] and "ai_mode" not in s.meta
    assert read_status(s.state_path)["ai_mode"] == "full"  # type: ignore[index]
    mode.write_choice(root, "main", "exits", T0)
    feed.closes.append(feed.closes[-1] * 0.99)
    events = s.cycle(feed.now())
    assert "AI_MODE_CHANGED" in [e["event"] for e in events]
    assert any("now exits (was full)" in x for x in sent)
    assert "EXITS ONLY" in seen[-1]["your_authority"]
    assert read_status(s.state_path)["ai_mode"] == "exits"  # type: ignore[index]
    # The history readers take the new event like any other.
    from trader.perps.history import read_events, read_history
    from trader.perps.trade_log import perps_trades

    logged = read_events(s.events_path)
    assert "AI_MODE_CHANGED" in [e["event"] for e in logged]
    assert perps_trades(logged, "main") == [] and read_history(s.events_path)

    again, _ = _session(tmp_path, feed, params=p, ai_ask=ask, ai_cfg=cfg, ai_mode_root=root)
    feed.closes.append(feed.closes[-1] * 0.99)
    assert "AI_MODE_CHANGED" not in [e["event"] for e in again.cycle(feed.now())]
    assert again.acct is not None and _runs(again.acct) == ("act", "exits")


# --- Telegram --------------------------------------------------------------------------------


def test_ai_command_writes_only_valid_choices_from_the_owner(tmp_path: Path) -> None:
    fake = Fake()
    handle_update(_client(fake), _msg("/ai main full", chat="999"), tmp_path, list)
    handle_update(_client(fake, chat=None), _msg("/ai main full"), tmp_path, list)
    assert fake.calls == [] and mode.read_choice(tmp_path, "main") is None
    for bad in ("/ai main", "/ai main yolo", "/ai top10 full", "/ai main-rules full",
                "/ai main act", "/ai main full now", "/ai ../x full"):  # fmt: skip
        handle_update(_client(fake), _msg(bad), tmp_path, list)
        assert "Usage" in fake.calls[-1][1]["text"], bad
    assert list(tmp_path.iterdir()) == []
    n = len(fake.calls)
    handle_update(_client(fake), _msg("/aim main full"), tmp_path, list)
    assert len(fake.calls) == n
    handle_update(_client(fake), _msg("/ai Degen EXITS"), tmp_path, list)
    assert mode.read_choice(tmp_path, "degen")["mode"] == "exits"  # type: ignore[index]
    handle_update(_client(fake), _msg("/ai all rules"), tmp_path, list)
    got = {a: mode.read_choice(tmp_path, a) for a in mode.ACCOUNTS}
    assert len(got) == 7 and all(c and c["mode"] == "rules" for c in got.values())


def test_the_choice_shares_the_file_with_the_approval_settings(tmp_path: Path) -> None:
    store = ap.ApprovalStore(tmp_path, "main-hybrid")
    settings = ap.ApprovalSettings(20, 70, D("0.5"))
    store.save([], [], settings)
    assert ap.write_wait(tmp_path, "main-hybrid", 5)
    mode.write_choice(tmp_path, "main-hybrid", "exits", T0)
    assert ap.write_threshold(tmp_path, "main-hybrid", 80)
    assert store.wait(settings) == 5 and store.threshold(settings) == 80
    assert mode.read_choice(tmp_path, "main-hybrid")["mode"] == "exits"  # type: ignore[index]


def test_ai_list_shows_the_true_mode_the_pull_back_and_the_gap(tmp_path: Path) -> None:
    state, root = tmp_path / "state", tmp_path / "approvals"
    state.mkdir()
    _copy(state, "9900")
    a = _acct()
    meta = {"equity_usd": "9700", "last_bar": "b1", "ai_authority": dict(REVOKED)}
    mode.publish(root, mode.status(a.params, meta, "main", state, asks=True))
    main = mode.command(root, "/ai", T0).splitlines()[0]
    assert main.startswith("main: AI mode limited; pulled back from full on Jan 01")
    assert "/ai main full" in main and "2.0 points behind" in main
    # Between candles the copy may be a bar off: the last real gap stays.
    _copy(state, "9900", bar="b2")
    mode.publish(root, mode.status(a.params, meta, "main", state, asks=True))
    assert "2.0 points behind" in mode.overview(root)
    mode.write_choice(root, "main", "full", T0 + timedelta(hours=1))
    text = mode.overview(root)
    assert "full asked, starts at its next candle check" in text
    assert "degen: no report from the bot yet" in text and len(text) < 4000


def test_a_save_that_fails_is_reported_and_never_raises(tmp_path: Path) -> None:
    blocked = tmp_path / "file"
    blocked.write_text("")
    assert "Could not save" in mode.command(blocked, "/ai main full", T0)
    mode.publish(blocked, mode.status(_acct().params, {}, "main", tmp_path, asks=False))


def test_startup_line_shows_the_mode_of_the_run_not_of_the_config(
    tmp_path: Path, monkeypatch: Any
) -> None:
    from trader.cli.perps import _ai_mode_status, _companions

    s, _ = _session(tmp_path, Feed(DOWN), params=_acct().params, ai_ask=lambda *a: None)
    s.meta = {"ai_authority": dict(REVOKED)}
    st = _ai_mode_status(s)
    assert st is not None and mode.line(st).startswith("AI mode limited; pulled back from full")
    monkeypatch.setenv("TRADER_CONFIGS_DIR", str(SHIPPED_CONFIGS))
    monkeypatch.setenv("TRADER_DATA_DIR", str(tmp_path))
    s.account = "spot-perps"
    (copy,) = _companions("spot-perps", s, print)
    assert copy.ai_mode_root is None and copy.ai_mode_config is None
    s.account, s.ai_mode_config = "main", SHIPPED
    st = _ai_mode_status(s)
    assert st is not None and "full asked, starts at its next" in mode.line(st)
    assert _ai_mode_status(copy) is None


def test_a_shipped_choice_dated_in_the_future_is_ignored(tmp_path: Path) -> None:
    """A mistyped year must not outrank every later /ai command until that day."""
    f = tmp_path / "ai_modes.yaml"
    row = 'accounts:\n  main: {mode: full, ref: X, approved_by: owner, approved_at: "%s"}\n'
    f.write_text(row % "2999-12-29T01:00:00+00:00")
    assert mode.read_shipped(f, "main") is None
    f.write_text(row % "2026-12-29T01:00:00+00:00")
    assert mode.read_shipped(f, "main") is not None
