"""Free news for the macro analyst (ADR-061): GDELT headlines and the Crypto Fear & Greed index.

Both are public and need no key. Nothing is sent but a search query. A source that fails is
left out; when both fail, the caller goes on without a fresh macro view.
"""

from __future__ import annotations

import json
import urllib.parse
import urllib.request
from typing import Any

GDELT = "https://api.gdeltproject.org/api/v2/doc/doc"
FEAR_GREED = "https://api.alternative.me/fng/?limit=3"
QUERY = (
    "(bitcoin OR crypto OR cryptocurrency OR ethereum OR stablecoin) AND "
    '(regulation OR SEC OR ETF OR "interest rate" OR "Federal Reserve" OR tariff OR war '
    "OR sanctions OR inflation OR hack OR ban)"
)
TIMEOUT_S = 20


def _get(url: str) -> Any:
    req = urllib.request.Request(url, headers={"User-Agent": "paper-trader-research/1.0"})
    with urllib.request.urlopen(req, timeout=TIMEOUT_S) as resp:  # noqa: S310 (fixed https)
        return json.loads(resp.read())


def fetch_news(max_headlines: int = 40) -> dict[str, Any]:
    """
    Recent headlines (last 24h, English) and the last three Fear & Greed readings.

    Args:
        max_headlines (int): Headlines to keep.

    Returns:
        dict[str, Any]: ``headlines`` (title, source, seen date) and ``fear_greed``.

    Raises:
        RuntimeError: When neither source answered.
    """
    out: dict[str, Any] = {}
    params = {
        "query": f"{QUERY} sourcelang:english",
        "mode": "ArtList",
        "format": "json",
        "maxrecords": str(max_headlines),
        "timespan": "24h",
        "sort": "DateDesc",
    }
    try:
        arts = _get(f"{GDELT}?{urllib.parse.urlencode(params)}").get("articles", [])
        out["headlines"] = [
            {
                "title": a.get("title", "")[:200],
                "source": a.get("domain"),
                "seen": a.get("seendate"),
            }
            for a in arts[:max_headlines]
        ]
    except Exception:  # noqa: BLE001 - one source down is not fatal
        pass
    try:
        out["fear_greed"] = [
            {"value": d.get("value"), "label": d.get("value_classification")}
            for d in _get(FEAR_GREED).get("data", [])
        ]
    except Exception:  # noqa: BLE001
        pass
    if not out:
        raise RuntimeError("no news source answered")
    return out
