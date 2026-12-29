"""Download the candles and funding the replays read, from Binance's public archive (ADR-107).

Exchange APIs are blocked in the cloud container; the archive's storage bucket is not. No
account, no keys. Every file is checked against its published SHA-256 before it is kept in
``<data_dir>/zips``, so running the command again only downloads what is missing.

Writes, per coin (USDT pairs, spot candles, USD-M perpetual funding):

* ``<coin>_4h.csv``, ``<coin>_1h.csv``: ``ts_utc,open,high,low,close,volume``, the format
  ``exp023_lib.load`` reads;
* ``<coin>_funding.csv``: ``hour_start_utc,rate``, the format ``trader.research.funding``
  reads. A payment covering h hours is spread evenly over the h hours before it.

Whole months come from the monthly files and the current month from the daily ones, up to
yesterday (UTC). Funding has monthly files only, so it stops at the end of last month.

Usage: uv run python research/fetch_history.py [data_dir] [--coins BTC,ETH,SOL]
           [--series 4h,1h,funding] [--since 2018-01]
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import io
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path

BUCKET = "https://s3-ap-northeast-1.amazonaws.com/data.binance.vision"
DEFAULT_DATA = Path("data/history")
SERIES = ("4h", "1h", "funding")
HOUR = timedelta(hours=1)
Get = Callable[[str], bytes]


def http_get(url: str) -> bytes:
    """GET with retries; a missing file fails at once."""
    for attempt in range(5):
        try:
            with urllib.request.urlopen(url, timeout=60) as r:  # noqa: S310
                return bytes(r.read())
        except urllib.error.HTTPError as e:
            if e.code < 500:
                raise
        except OSError:
            pass
        time.sleep(2**attempt)
    raise OSError(f"gave up on {url}")


def list_zips(prefix: str, get: Get) -> list[str]:
    """Every zip key under ``prefix`` (the bucket lists at most 1,000 keys a page)."""
    keys: list[str] = []
    marker = ""
    while True:
        query = urllib.parse.urlencode({"prefix": prefix, "marker": marker})
        page = get(f"{BUCKET}?{query}").decode()
        found = re.findall(r"<Key>([^<]+)</Key>", page)
        keys += [k for k in found if k.endswith(".zip")]
        if "<IsTruncated>true</IsTruncated>" not in page or not found:
            return keys
        marker = found[-1]


def wanted(coin: str, series: str, since: str, get: Get) -> list[str]:
    """Monthly files from ``since`` on, plus daily files for months without a monthly one."""
    pair = f"{coin}USDT"
    if series == "funding":
        keys = list_zips(f"data/futures/um/monthly/fundingRate/{pair}/", get)
        return [k for k in keys if k[-11:-4] >= since]
    tail = f"klines/{pair}/{series}/"
    monthly = [k for k in list_zips(f"data/spot/monthly/{tail}", get) if k[-11:-4] >= since]
    last = max((k[-11:-4] for k in monthly), default="")
    if not last:
        return []
    # Reason: listing from the newest month on avoids paging through years of daily files.
    daily = []
    month = datetime.strptime(last, "%Y-%m")
    while month <= datetime.now(UTC).replace(tzinfo=None):
        month = (month + timedelta(days=32)).replace(day=1)
        daily += list_zips(f"data/spot/daily/{tail}{pair}-{series}-{month:%Y-%m}", get)
    return monthly + daily


def download(key: str, zips: Path, get: Get) -> bytes:
    """The zip's bytes: the kept copy, or a fresh one once its checksum matches."""
    path = zips / key.rsplit("/", 1)[1]
    if path.exists():
        return path.read_bytes()
    body = get(f"{BUCKET}/{key}")
    published = get(f"{BUCKET}/{key}.CHECKSUM").decode().split()[0]
    if hashlib.sha256(body).hexdigest() != published:
        raise ValueError(f"checksum mismatch: {key}")
    zips.mkdir(parents=True, exist_ok=True)
    _write(path, body)
    return body


def _write(path: Path, body: bytes) -> None:
    tmp = path.with_name(path.name + ".part")
    tmp.write_bytes(body)
    tmp.replace(path)


def read_zip(body: bytes) -> list[list[str]]:
    """Data rows of the archive's one CSV (some files have a header line, some do not)."""
    with zipfile.ZipFile(io.BytesIO(body)) as z:
        text = z.read(z.namelist()[0]).decode()
    return [r for r in csv.reader(io.StringIO(text)) if r and r[0].isdigit()]


def when(stamp: str) -> datetime:
    """Open time; the archive moved from milliseconds to microseconds in 2025."""
    n = int(stamp)
    return datetime.fromtimestamp(n / (1_000_000 if n > 10**14 else 1000), tz=UTC)


def to_csv(series: str, rows: list[list[str]]) -> tuple[str, list[datetime]]:
    """The output file's text and its timestamps, ascending."""
    out: dict[datetime, str] = {}
    for r in rows:
        t = when(r[0])
        if series != "funding":
            out[t] = ",".join(r[1:6])
            continue
        hours = int(r[1])
        # Reason: payments are stamped a few milliseconds after the hour.
        paid = datetime.fromtimestamp(round(t.timestamp() / 3600) * 3600, tz=UTC)
        for h in range(1, hours + 1):
            out[paid - h * HOUR] = repr(float(r[2]) / hours)
    head = "hour_start_utc,rate" if series == "funding" else "ts_utc,open,high,low,close,volume"
    times = sorted(out)
    lines = [f"{t:%Y-%m-%dT%H:%M:%SZ},{out[t]}" for t in times]
    return "\n".join([head, *lines]) + "\n", times


def fetch(coin: str, series: str, data: Path, since: str, get: Get = http_get) -> str:
    """Write one file and return a one-line summary, with the number of missing bars."""
    keys = wanted(coin, series, since, get)
    if not keys:
        raise ValueError(f"no {coin}USDT {series} files in the archive since {since}")
    with ThreadPoolExecutor(16) as pool:
        bodies = list(pool.map(lambda k: download(k, data / "zips", get), keys))
    rows = [r for body in bodies for r in read_zip(body)]
    text, times = to_csv(series, rows)
    _write(data / f"{coin.lower()}_{series}.csv", text.encode())
    step = 4 * HOUR if series == "4h" else HOUR
    gaps = round((times[-1] - times[0]) / step) + 1 - len(times)
    span = f"{times[0]:%Y-%m-%d %H:%M} to {times[-1]:%Y-%m-%d %H:%M}"
    return f"{coin} {series}: {len(times)} rows, {span}, {gaps} missing"


def main(argv: list[str], get: Get = http_get) -> int:
    """Fetch every coin and series; exit 1 when any of them failed."""
    p = argparse.ArgumentParser(description="Binance public archive to replay CSV files")
    p.add_argument("data", nargs="?", type=Path, default=DEFAULT_DATA)
    p.add_argument("--coins", default="BTC,ETH,SOL")
    p.add_argument("--series", default=",".join(SERIES))
    p.add_argument("--since", default="2018-01", help="first month, YYYY-MM")
    a = p.parse_args(argv)
    coins, series = a.coins.upper().split(","), a.series.split(",")
    if bad := sorted(set(series) - set(SERIES)):
        p.error(f"unknown series {bad}; choose from {SERIES}")
    if bad := [c for c in coins if not re.fullmatch(r"[A-Z0-9]{1,15}", c)]:
        p.error(f"bad coin names {bad}")
    a.data.mkdir(parents=True, exist_ok=True)
    failed = 0
    for c in coins:
        for s in series:
            try:
                print(fetch(c, s, a.data, a.since, get), flush=True)
            except (OSError, ValueError, zipfile.BadZipFile) as e:
                failed += 1
                print(f"FAILED: {e}", file=sys.stderr, flush=True)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
