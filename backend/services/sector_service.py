"""
Sector lookup for the portfolio-concentration cap ("the Lookout") and
ScoreKeeper's sector-level analytics.

A fixed map (config.SECTOR_MAP) covers the watchlist — predictable, free,
no yfinance rate-limit risk, and yfinance's own sector labels are broad
enough for this watchlist (every bank plus BAJFINANCE lands under
"Financial Services") that a live call wouldn't actually be more precise.
Falls back to fundamental_service's live sector for anything not in the
map, cached per symbol per day (including failures, so a bad symbol
doesn't retry every call).
"""

import logging
from datetime import date
from typing import Dict, Tuple

from config import settings

logger = logging.getLogger(__name__)

UNKNOWN = "UNKNOWN"

_cache: Dict[str, Tuple[str, date]] = {}  # symbol -> (sector, cached_on)


def get_sector(symbol: str) -> str:
    symbol = symbol.upper().strip()

    mapped = settings.SECTOR_MAP.get(symbol)
    if mapped:
        return mapped

    cached = _cache.get(symbol)
    if cached and cached[1] == date.today():
        return cached[0]

    sector = UNKNOWN
    try:
        from services import fundamental_service
        data = fundamental_service.fetch_fundamentals(symbol)
        fetched = (data or {}).get("sector") or ""
        if fetched:
            sector = fetched.upper().replace(" ", "_")
    except Exception as e:
        logger.warning(f"Could not fetch sector for {symbol}, treating as {UNKNOWN}: {e}")

    _cache[symbol] = (sector, date.today())
    return sector
