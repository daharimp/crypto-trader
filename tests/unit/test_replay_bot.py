"""The perps replay command: changes, pass rule, loss limit, sealed window (ADR-107)."""

import math
import sys
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "research"))

import replay_bot as rb  # noqa: E402
import run_exp039 as x39  # noqa: E402
import run_exp045 as x45  # noqa: E402

from trader.perps.params import load_perps_file, resolve  # noqa: E402

CONFIGS = Path(__file__).resolve().parents[2] / "configs"
MAIN = load_perps_file(CONFIGS, "jupiter.yaml")


def stats(sharpe: float, dd: float, end: float = 1.0) -> dict[str, float]:
    return {"sharpe": sharpe, "dd": dd, "end": end}


def write_candles(data: Path, days: int) -> None:
    """Three coins of 4h candles from 2024-01-01 with slow waves, so trades happen."""
    t0 = datetime(2024, 1, 1, tzinfo=UTC)
    for k, coin in enumerate(("btc", "eth", "sol")):
        px = [100 * math.exp(0.25 * math.sin(i / 60 + k)) for i in range(days * 6 + 1)]
        lines = ["ts_utc,open,high,low,close,volume"]
        for i in range(days * 6):
            o, c = px[i], px[i + 1]
            t = t0 + timedelta(hours=4 * i)
            lines.append(
                f"{t:%Y-%m-%dT%H:%M:%SZ},{o},{max(o, c) * 1.004},{min(o, c) * 0.996},{c},1"
            )
        (data / f"{coin}_4h.csv").write_text("\n".join(lines) + "\n")


@pytest.fixture
def small(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """120 days of candles, short windows, and globals put back afterwards."""
    write_candles(tmp_path, 120)
    monkeypatch.setenv("TRADER_CONFIGS_DIR", str(CONFIGS))
    day = lambda n: datetime(2024, 1, 1, tzinfo=UTC) + timedelta(days=n)  # noqa: E731
    monkeypatch.setattr(x45, "WINDOWS", {"dev": (day(50), day(80)), "hold": (day(80), day(110))})
    monkeypatch.setattr(x39, "COINS", x39.COINS)
    monkeypatch.setattr(rb.lib, "PaperPerpsAccount", rb.lib.PaperPerpsAccount)
    monkeypatch.setattr(rb, "_REPLAYER", None)
    return tmp_path


def test_change_edits_a_copy_and_size_scales_both_ends() -> None:
    name, change = rb.parse_change("half: size=0.5, stop_loss_pct_of_collateral=20")
    p, now = rb.changed(MAIN, change), resolve(MAIN)
    assert name == "half"
    assert p.max_collateral_per_position_pct == now.max_collateral_per_position_pct / 2
    assert p.min_collateral_per_position_pct == now.min_collateral_per_position_pct / 2
    assert p.stop_loss_pct_of_collateral == Decimal(20)
    assert resolve(MAIN) == now and rb.changed(MAIN, {}) == now


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"take_profit_1_chart_max_r": "1.5"}, "not modelled"),
        ({"ai_decisions": "off"}, "not modelled"),
        ({"stop_loss_pct_of_collateral": "off"}, "stop_loss"),
        ({"max_leverag": "5"}, "max_leverag"),
        ({"size": "0"}, "positive"),
        ({"size": "half"}, "not a number"),
        ({"cooldown_after_loss_hours": "off"}, "not a risk setting"),
    ],
)
def test_change_that_would_mislead_is_refused(change: dict[str, str], message: str) -> None:
    with pytest.raises(ValueError, match=message):
        rb.changed(MAIN, change)


def test_an_account_without_a_stop_is_refused_even_without_a_ladder() -> None:
    cfg = load_perps_file(CONFIGS, "jupiter-spot-perps.yaml")
    with pytest.raises(Exception, match="stop_loss_pct_of_collateral"):
        rb.changed(cfg, {"stop_loss_pct_of_collateral": "off"})


def test_rule_needs_both_windows_and_recent() -> None:
    now = {"dev": stats(1.0, 50), "hold": stats(1.0, 50), "recent": stats(1.0, 50, 10_000)}
    good = {"dev": stats(1.1, 52), "hold": stats(1.1, 40), "recent": stats(0.5, 60, 10_000)}
    assert rb.Rule().failures(now, good) == []
    # Edge: an equal Sharpe is not higher.
    assert rb.Rule().failures(now, now) == ["dev Sharpe", "hold Sharpe"]
    bad = {**good, "hold": stats(1.2, 52.1), "recent": stats(2, 1, 9_999)}
    assert rb.Rule().failures(now, bad) == ["hold drawdown", "recent ends lower"]


@pytest.mark.parametrize(
    ("per_pct", "limit", "size"),
    [(1.0, 15, 14), (0.7, 15, 21), (0.1, 15, 100), (20.0, 15, None), (15.0, 15, None)],
)
def test_largest_size_stays_under_the_limit(per_pct: float, limit: float, size: int | None) -> None:
    assert rb.largest_size(lambda pct: pct * per_pct, limit) == size


def test_sealed_window_opens_once_per_candidate(tmp_path: Path) -> None:
    ledger = tmp_path / "LEDGER.md"
    ledger.write_text(rb.LEDGER.read_text(encoding="utf-8"), encoding="utf-8")
    end = datetime(2027, 6, 1, tzinfo=UTC)
    rb.open_forward(ledger, MAIN, "main", "wide", {"size": "0.5"}, end)
    low, high = (f"{(MAIN.risk[k].value / 2).normalize():f}" for k in rb.SIZE_KEYS)
    row = f"| main | wide | {rb.SIZE_KEYS[1]}={high} {rb.SIZE_KEYS[0]}={low} | 2027-06-01 |"
    assert row in ledger.read_text(encoding="utf-8")
    rb.open_forward(ledger, MAIN, "degen", "wide", {"size": "0.5"}, end)
    spelled_out = {rb.SIZE_KEYS[0]: low, rb.SIZE_KEYS[1]: high}
    for name, change in (
        ("wide", {"size": "0.4"}),
        ("renamed", {"size": "0.5"}),
        ("zero", {"size": "0.50"}),
        ("exponent", {"size": "5e-1"}),
        ("keys", spelled_out),
    ):
        with pytest.raises(ValueError, match="already opened"):
            rb.open_forward(ledger, MAIN, "main", name, change, end)
    # The same bet after the file itself was halved is still the same candidate.
    raw = MAIN.model_dump()
    for k in rb.SIZE_KEYS:
        raw["risk"][k]["value"] /= 2
    halved = type(MAIN).model_validate(raw)
    with pytest.raises(ValueError, match="already opened"):
        rb.open_forward(ledger, halved, "main", "later", {"size": "1"}, end)
    rb.open_forward(ledger, MAIN, "main", "smaller", {"size": "0.4"}, end)


def test_a_name_cannot_break_the_ledger_row() -> None:
    with pytest.raises(ValueError, match="name"):
        rb.parse_change("a|b:size=0.5")


def test_command_prints_the_rule_before_the_results(
    small: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    args = ["main", "--data", str(small), "--jobs", "1"]
    assert rb.main([*args, "--change", "same:size=1", "--change", "half:size=0.5"]) == 0
    out = capsys.readouterr().out
    assert out.index("Rule, fixed") < out.index("max DD %")
    rows = [line.split() for line in out.splitlines()]
    table = {(r[0], r[1]): r[2:] for r in rows if len(r) == 7 and r[1] in ("dev", "hold")}
    assert int(table["today", "dev"][-1]) > 0
    assert table["same", "dev"] == table["today", "dev"]
    assert float(table["half", "dev"][3]) < float(table["today", "dev"][3])
    assert "same: FAIL (dev Sharpe, hold Sharpe)" in out


def test_loss_limit_reports_a_size(small: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert rb.main(["main", "--data", str(small), "--jobs", "1", "--loss-limit", "2"]) == 0
    assert "largest bet size under a 2% drop is" in capsys.readouterr().out


def test_bad_requests_exit_2_and_open_nothing(
    small: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    ledger = small / "LEDGER.md"
    ledger.write_text("## Sealed window openings\n", encoding="utf-8")
    monkeypatch.setattr(rb, "LEDGER", ledger)
    args = ["main", "--data", str(small)]
    assert rb.main([*args, "--forward"]) == 2
    assert rb.main([*args, "--forward", "--change", "half:size=0.5"]) == 2  # no 2027 candles
    assert ledger.read_text(encoding="utf-8") == "## Sealed window openings\n"
    assert rb.main(["main", "--data", str(small / "none")]) == 2
    assert "fetch_history.py" in capsys.readouterr().err


def test_an_unresolved_account_exits_3() -> None:
    # The test suite's default configs are all TBD.
    assert rb.main(["main", "--loss-limit", "15"]) == 3


def test_one_coin_replays(small: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert rb.main(["main", "--data", str(small), "--jobs", "1", "--coins", "BTC"]) == 0
    assert "coins BTC;" in capsys.readouterr().out


@pytest.mark.parametrize(("first", "last"), [(0, 105), (60, 120)])
def test_candles_that_miss_part_of_a_window_get_a_plain_error(
    small: Path, capsys: pytest.CaptureFixture[str], first: int, last: int
) -> None:
    for f in small.glob("*_4h.csv"):
        head, *rows = f.read_text().splitlines()
        f.write_text("\n".join([head, *rows[first * 6 : last * 6]]) + "\n")
    assert rb.main(["main", "--data", str(small), "--jobs", "1"]) == 2
    assert "do not cover" in capsys.readouterr().err
