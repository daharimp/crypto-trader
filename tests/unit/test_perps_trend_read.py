"""Reading the 4h trend from closed 4h candles only (ADR-091).

Values are TEST FIXTURES with no market meaning, except the shipped configs read on purpose.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal as D
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

import trader.perps.session as session_module
from tests.conftest import SHIPPED_CONFIGS
from tests.perps_support import fixture_file, fixture_params
from trader.perps.account_state import settings_change, settings_record
from trader.perps.math import PerpSide
from trader.perps.params import PerpsConfigFile, load_perps_params, resolve, settings_summary
from trader.perps.session import PerpsSession

T0 = datetime(2026, 1, 1, tzinfo=UTC)
HOUR = timedelta(hours=1)
STEP = {"1h": HOUR, "4h": 4 * HOUR}
# Hourly closes: a rise to 110, one dip inside the 08:00-12:00 candle, then a fall for good.
DIP_AT, TURN_AT = 9, 13


def _close(hour: int) -> float:
    return 90.0 if hour == DIP_AT or hour >= TURN_AT else 110.0


class Feed:
    """Hourly and 4h candles as an exchange would show them at ``now``; 4h can lag."""

    def __init__(self) -> None:
        self.now = T0
        self.publish_4h_late = False

    def __call__(self, symbol: str, tf: str) -> list[list[float]]:
        step, rows = STEP[tf], []
        o = T0 - 60 * step
        while o <= self.now:
            hours = (o - T0) // HOUR
            last = hours + step // HOUR - 1
            c = _close(min(last, (self.now - T0) // HOUR))
            rows.append([o.timestamp() * 1000, c, c, c, c, 1.0])
            o += step
        if tf == "4h" and self.publish_4h_late and (self.now - T0) % step < HOUR:
            rows.pop()
        return rows


def _side(closes: list[D]) -> PerpSide | None:
    """Long at or above 100 on the newest close it is given, short below."""
    return (PerpSide.LONG if closes[-1] >= 100 else PerpSide.SHORT) if closes else None


def _sides(tmp: Path, trend_read: str | None, late: bool = False) -> dict[int, str]:
    """The side the signal gives at each hourly decision, by hour of the day."""
    feed = Feed()
    feed.publish_4h_late = late
    params = replace(fixture_params(), trend_read=trend_read)
    s = PerpsSession(
        params,
        feed,
        tmp / "state.json",
        tmp / "events.jsonl",
        signal=_side,
        signal_name="test",
        timeframe="1h",
        trend_timeframe="4h",
        settle_seconds=0,
    )
    seen: list[list[D]] = []
    s.signal = lambda closes: (seen.append(closes), _side(closes))[1]  # type: ignore[func-returns-value]
    out = {}
    for hour in range(8, 18):
        feed.now = T0 + hour * HOUR + timedelta(minutes=4)
        seen.clear()
        s.cycle(feed.now)
        side = _side(seen[-1])
        assert side is not None
        out[hour] = side.value
    return out


def test_a_dip_inside_a_4h_candle_flips_only_an_account_that_counts_it(tmp_path: Path) -> None:
    today = _sides(tmp_path / "a", None)
    closed = _sides(tmp_path / "b", "closed")
    # The hour closing at 10:00 dipped; the 4h candle that held it closed back up at 12:00.
    assert today[10] == "short" and today[11] == "long"
    assert all(closed[h] == "long" for h in range(8, 16))


def test_a_real_turn_is_followed_as_soon_as_its_4h_candle_closes(tmp_path: Path) -> None:
    assert _sides(tmp_path / "a", None)[14] == "short"  # the first hourly close below
    closed = _sides(tmp_path / "b", "closed")
    assert closed[15] == "long" and closed[16] == "short"


def test_a_4h_candle_the_exchange_has_not_published_yet_is_not_missed(tmp_path: Path) -> None:
    assert _sides(tmp_path, "closed", late=True)[16] == "short"


def test_the_ai_gets_the_averages_the_rule_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    got: list[dict[str, list[D]]] = []

    def spy(*args: Any) -> set[str]:
        got.append(args[8])  # views: the closes behind trend_sma50 and trend_sma200
        return set()

    monkeypatch.setattr(session_module, "ai_step", spy)
    feed = Feed()
    feed.now = T0 + timedelta(hours=10, minutes=4)  # the hour that just closed dipped to 90
    for name, read, newest in (("a", None, D(90)), ("b", "closed", D(110))):
        params = replace(fixture_params(), trend_read=read, ai_decisions="act")
        s = PerpsSession(
            params,
            feed,
            tmp_path / name / "state.json",
            tmp_path / name / "events.jsonl",
            timeframe="1h",
            trend_timeframe="4h",
            settle_seconds=0,
        )
        s.ai_ask, s.ai_cfg = object(), object()  # type: ignore[assignment]
        s.cycle(feed.now)
        assert all(closes[-1] == newest for closes in got.pop().values())


def test_an_account_on_its_own_timeframe_ignores_the_setting(tmp_path: Path) -> None:
    s = PerpsSession(
        replace(fixture_params(), trend_read="closed"),
        Feed(),
        tmp_path / "state.json",
        tmp_path / "events.jsonl",
        timeframe="4h",
    )
    closes = [D(1), D(2)]
    assert s._signal_closes(closes, T0 + 3 * HOUR) == closes


def test_an_unknown_value_is_refused_and_absent_means_off() -> None:
    raw = fixture_file()
    assert resolve(PerpsConfigFile.model_validate(raw)).trend_read is None
    with pytest.raises(ValidationError, match="trend_read"):
        PerpsConfigFile.model_validate({**raw, "trend_read": "open"})


def test_other_accounts_do_not_report_the_new_setting_as_a_change() -> None:
    params = fixture_params()
    old = settings_record(params)
    del old["trend_read"]  # saved by the code before ADR-091
    assert settings_change({"config_version": params.version, "settings": old}, params) is None


def test_only_the_degen_accounts_use_it_and_their_risk_values_stay() -> None:
    on = {"jupiter-degen.yaml", "degen-500.yaml"}
    for f in sorted((SHIPPED_CONFIGS / "perps").glob("*.yaml")):
        p = load_perps_params(SHIPPED_CONFIGS, f.name)
        assert p.trend_read == ("closed" if f.name in on else None), f.name
    degen = load_perps_params(SHIPPED_CONFIGS, "jupiter-degen.yaml")
    assert settings_summary(degen)["trend_read"] == "closed"
    assert (degen.stop_loss_pct_of_collateral, degen.breakeven_at_r) == (D(30), D("1.5"))
