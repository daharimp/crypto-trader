"""Flip small on a breakout against the trend (ADR-077, owner card 2026-12-16)."""

from __future__ import annotations

from datetime import datetime, timedelta
from decimal import Decimal as D
from pathlib import Path

import pytest
from pydantic import ValidationError

from tests.conftest import SHIPPED_CONFIGS
from tests.perps_support import T0, fixture_file
from trader.perps.math import PerpSide
from trader.perps.params import (
    MIN_SIZE_KEY,
    PerpsConfigFile,
    PerpsParams,
    load_perps_params,
    resolve,
    settings_summary,
)
from trader.perps.reversal import apply_reversals, step_reversal
from trader.perps.session import PerpsSession
from trader.perps.simulator import PaperPerpsAccount

LONG, SHORT = PerpSide.LONG, PerpSide.SHORT
H4 = timedelta(hours=4)
RANGE = {MIN_SIZE_KEY: "10"}  # with the fixture's 20% cap: 10% to 20% of equity


def _closes(*values: float) -> list[D]:
    return [D(str(v)) for v in values]


def _params(bars: int | None = 30, **overrides: str) -> PerpsParams:
    f = fixture_file(**{**RANGE, **overrides})
    if bars is not None:
        f["reversal_breakout_bars"] = bars
    return resolve(PerpsConfigFile.model_validate(f))


# --- the detector ----------------------------------------------------------------------------
def test_a_close_above_the_last_n_highs_in_a_downtrend_turns_a_long_reversal_on() -> None:
    closes = _closes(*[100] * 30, 101)
    assert step_reversal(None, SHORT, closes, 30) == LONG


def test_a_close_below_the_last_n_lows_in_an_uptrend_turns_a_short_reversal_on() -> None:
    closes = _closes(*[100] * 30, 99)
    assert step_reversal(None, LONG, closes, 30) == SHORT


def test_no_breakout_means_no_reversal() -> None:
    closes = _closes(*[100] * 15, 105, *[100] * 14, 104)  # 104 is below the 105 high
    assert step_reversal(None, SHORT, closes, 30) is None


def test_a_reversal_that_is_on_stays_on_until_the_half_window_low_breaks() -> None:
    holding = _closes(*[100] * 16, *[110] * 13, 105, 109)  # 109 is above the 15-bar low
    assert step_reversal(LONG, SHORT, holding, 30) == LONG
    failed = _closes(*[110] * 30, 108)  # below the lowest of the last 15 closes
    assert step_reversal(LONG, SHORT, failed, 30) is None


def test_a_short_reversal_ends_when_the_half_window_high_breaks() -> None:
    assert step_reversal(SHORT, LONG, _closes(*[90] * 30, 91), 30) is None


def test_a_reversal_ends_once_the_trend_rule_agrees_with_it() -> None:
    # The trend turned long, so the "long reversal" is now an ordinary trend trade.
    assert step_reversal(LONG, LONG, _closes(*[100] * 30, 120), 30) is None


def test_warming_up_or_no_trend_means_no_reversal() -> None:
    assert step_reversal(None, SHORT, _closes(*[100] * 30), 30) is None  # only 30 closes
    assert step_reversal(LONG, None, _closes(*[100] * 30, 101), 30) is None


@pytest.mark.parametrize("bars", [0, 29, 361])
def test_a_breakout_length_outside_the_allowed_span_is_refused(bars: int) -> None:
    with pytest.raises(ValueError, match="breakout_bars"):
        step_reversal(None, SHORT, _closes(*[100] * 400), bars)


# --- the setting -----------------------------------------------------------------------------
def test_the_setting_is_off_unless_the_file_sets_it() -> None:
    p = _params(None)
    assert p.reversal_breakout_bars is None
    assert settings_summary(p)["reversal_breakout_bars"] is None
    assert settings_summary(_params(180))["reversal_breakout_bars"] == 180


def test_a_reversal_without_a_size_range_fails_closed() -> None:
    with pytest.raises(ValueError, match=MIN_SIZE_KEY):
        _params(30, **{MIN_SIZE_KEY: ""})


@pytest.mark.parametrize("bars", [10, 400])
def test_a_reversal_length_outside_30_to_360_bars_is_refused(bars: int) -> None:
    with pytest.raises(ValidationError):
        _params(bars)


def test_owner_turned_the_slow_flip_on_for_main_and_spot_perps_only() -> None:
    # UD-44 (card 2026-12-16): 180 bars on main and spot-perps; degen and the twins stay off.
    on = {"jupiter.yaml", "jupiter-spot-perps.yaml"}
    for name in (*on, "jupiter-degen.yaml", "main-500.yaml", "spot-perps-500.yaml"):
        bars = load_perps_params(SHIPPED_CONFIGS, name).reversal_breakout_bars
        assert bars == (180 if name in on else None)


# --- the account and the session ------------------------------------------------------------
def test_apply_reversals_points_the_target_journals_and_remembers() -> None:
    acct = PaperPerpsAccount.start(_params(30), T0)
    meta: dict[str, object] = {}
    targets: dict[str, PerpSide | None] = {"SOL": SHORT, "ETH": SHORT}
    views = {"SOL": _closes(*[100] * 30, 101), "ETH": _closes(*[100] * 31)}
    assert apply_reversals(acct, meta, targets, views, T0) == {"SOL"}
    assert targets == {"SOL": LONG, "ETH": SHORT}
    assert meta["reversals"] == {"SOL": "long"}
    on = [e for e in acct.events if e["event"] == "REVERSAL_ON"]
    assert [(e["market"], e["side"], e["trend"]) for e in on] == [("SOL", "long", "short")]
    # Next bar the bounce fails: the state clears and the trend side comes back.
    targets = {"SOL": SHORT, "ETH": SHORT}
    views["SOL"] = _closes(*[101] * 30, 99)
    assert apply_reversals(acct, meta, targets, views, T0 + H4) == set()
    assert targets["SOL"] == SHORT and meta["reversals"] == {}
    assert acct.events[-1]["event"] == "REVERSAL_OFF"


def test_with_the_setting_off_nothing_changes_and_old_state_is_dropped() -> None:
    acct = PaperPerpsAccount.start(_params(None), T0)
    before = list(acct.events)
    meta: dict[str, object] = {"reversals": {"SOL": "long"}}
    targets: dict[str, PerpSide | None] = {"SOL": SHORT}
    assert apply_reversals(acct, meta, targets, {"SOL": _closes(*[100] * 30, 101)}, T0) == set()
    assert targets == {"SOL": SHORT} and "reversals" not in meta and acct.events == before


class _Feed:
    """SOL climbs every 4h bar; ETH is flat."""

    def __call__(self, symbol: str, timeframe: str) -> list[list[float]]:
        step = timedelta(days=1) if timeframe == "1d" else H4
        rate = 1.01 if symbol == "SOL/USD" else 1.0
        rows, prev = [], 100.0
        for i in range(61 if timeframe == "4h" else 12):
            c = prev * rate
            rows.append([int((T0 + i * step).timestamp() * 1000), prev, c, prev, c, 1.0])
            prev = c
        return rows


def _always_short(closes: list[D]) -> PerpSide | None:
    return SHORT


def _session(tmp: Path, params: PerpsParams) -> PerpsSession:
    return PerpsSession(
        params,
        _Feed(),
        tmp / "state.json",
        tmp / "events.jsonl",
        signal=_always_short,
        signal_name="scripted",
    )


def test_session_flips_a_breakout_small_and_keeps_the_trend_side_elsewhere(
    tmp_path: Path,
) -> None:
    s = _session(tmp_path, _params(30))
    now: datetime = T0 + 60 * H4 + timedelta(minutes=2)
    s.cycle(now)
    assert s.acct is not None
    sol, eth = s.acct.positions["SOL"], s.acct.positions["ETH"]
    assert (sol.side, eth.side) == (LONG, SHORT)
    # The reversal posts the bottom of the 10-20% range: $100 of the $1,000 account.
    assert sol.collateral_usd == D("100.00")
    assert s.meta is not None and s.meta["reversals"] == {"SOL": "long"}
    # A restart carries the state over (it is saved with the session).
    again = _session(tmp_path, _params(30))
    again._load()
    assert again.meta is not None and again.meta["reversals"] == {"SOL": "long"}


def test_session_with_the_setting_off_stays_with_the_trend(tmp_path: Path) -> None:
    s = _session(tmp_path, _params(None))
    s.cycle(T0 + 60 * H4 + timedelta(minutes=2))
    assert s.acct is not None
    assert {m: p.side for m, p in s.acct.positions.items()} == {"SOL": SHORT, "ETH": SHORT}
