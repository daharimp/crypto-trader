"""The research downloader: candle format, funding format, checksums, resume (ADR-107)."""

import hashlib
import io
import sys
import urllib.parse
import zipfile
from datetime import UTC, datetime
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "research"))

import exp023_lib as base  # noqa: E402
import fetch_history as fh  # noqa: E402

from trader.research.funding import load_funding  # noqa: E402

KLINES = "data/spot/{}/klines/BTCUSDT/4h/BTCUSDT-4h-{}.zip"
FUNDING = "data/futures/um/monthly/fundingRate/BTCUSDT/BTCUSDT-fundingRate-2024-01.zip"


def ms(*when: int) -> int:
    return int(datetime(*when, tzinfo=UTC).timestamp() * 1000)


def zipped(text: str) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        z.writestr("x.csv", text)
    return out.getvalue()


class Archive:
    """The bucket: listings (one key a page), files and checksums; records what was fetched."""

    def __init__(self, files: dict[str, bytes]) -> None:
        self.files, self.got = files, []

    def __call__(self, url: str) -> bytes:
        if "?" in url:
            q = urllib.parse.parse_qs(url.partition("?")[2], keep_blank_values=True)
            keys = sorted(k for k in self.files if k.startswith(q["prefix"][0]))
            left = [k for k in keys if k > q["marker"][0]]
            more = "true" if len(left) > 1 else "false"
            page = "".join(f"<Key>{k}</Key>" for k in left[:1])
            return f"<IsTruncated>{more}</IsTruncated>{page}".encode()
        key = url.removeprefix(fh.BUCKET + "/")
        self.got.append(key)
        if key.endswith(".CHECKSUM"):
            return f"{hashlib.sha256(self.files[key[:-9]]).hexdigest()}  x.zip".encode()
        return self.files[key]


def archive() -> Archive:
    return Archive(
        {
            KLINES.format("monthly", "2024-01"): zipped(
                f"{ms(2024, 1, 31, 20)},1,3,0.5,2,10,junk\n"
            ),
            # The archive switched to microseconds and some files start with a header.
            KLINES.format("daily", "2024-02-01"): zipped(
                f"open_time,open,high\n{ms(2024, 2, 1, 0) * 1000},2,4,1,3,11,junk\n"
            ),
            # Already covered by the monthly file, so it must not be fetched.
            KLINES.format("daily", "2024-01-31"): zipped("0,9,9,9,9,9\n"),
            FUNDING: zipped(f"calc_time,h,rate\n{ms(2024, 1, 1, 8) + 7},8,0.0008\n"),
        }
    )


def test_candles_are_written_in_the_format_the_replay_reads(tmp_path: Path) -> None:
    get = archive()
    assert fh.main([str(tmp_path), "--coins", "btc", "--series", "4h"], get) == 0
    rows = base.load(tmp_path, "BTC", "4h")
    assert [r[0] for r in rows] == [
        datetime(2024, 1, 31, 20, tzinfo=UTC),
        datetime(2024, 2, 1, tzinfo=UTC),
    ]
    assert [str(x) for x in rows[1][1:]] == ["2", "4", "1", "3"]
    assert not any("2024-01-31" in k for k in get.got)


def test_funding_is_spread_over_the_hours_it_covers(tmp_path: Path) -> None:
    fh.main([str(tmp_path), "--coins", "BTC", "--series", "funding"], archive())
    f = load_funding(str(tmp_path / "btc_funding.csv"))
    assert len(f) == 8 and f.sum() == pytest.approx(0.0008)
    assert (f.index[0].hour, f.index[-1].hour) == (0, 7)


def test_second_run_downloads_nothing_again(tmp_path: Path) -> None:
    args = [str(tmp_path), "--coins", "BTC", "--series", "4h"]
    fh.main(args, archive())
    again = archive()
    assert fh.main(args, again) == 0
    assert again.got == []


def test_a_bad_checksum_or_unknown_coin_fails_and_keeps_nothing(tmp_path: Path) -> None:
    good = archive()

    def tampered(url: str) -> bytes:
        body = good(url)
        return b"0" * 64 + b"  x.zip" if url.endswith(".CHECKSUM") else body

    assert fh.main([str(tmp_path), "--coins", "BTC", "--series", "4h"], tampered) == 1
    assert not list(tmp_path.glob("*.csv")) and not list(tmp_path.glob("zips/*"))
    assert fh.main([str(tmp_path), "--coins", "NOPE", "--series", "4h"], archive()) == 1
