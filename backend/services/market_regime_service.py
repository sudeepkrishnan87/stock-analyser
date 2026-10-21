"""
Nifty 50 trend read — the market-context half of "the Lookout". Not a hard
gate: the system's whole design is a human approving every trade, and with
only a handful of real trades so far there's no statistical basis yet to
justify an automatic veto (see docs/enrichment.md item #3). This just
answers "is the broader market working with or against this signal's
direction" and surfaces it as a warning, so the decision stays with the
person approving, not a formula.
"""

import logging
from datetime import datetime, timedelta
from typing import Dict, Optional

import pytz

logger = logging.getLogger(__name__)
IST = pytz.timezone("Asia/Kolkata")

# Zerodha's well-known NIFTY 50 index instrument token — not derivable from
# get_instrument_token() (that only searches the equity instrument dump).
NIFTY50_TOKEN = "256265"

_CACHE_MINUTES = 30
_cache: Dict[str, object] = {"result": None, "at": None}


def get_regime(broker=None) -> Dict:
    """
    Returns {"regime": "BULL"|"BEAR"|"NEUTRAL"|"UNKNOWN", "close": ..,
    "sma50": .., "slope_pct": .., "pct_from_sma50": ..}. Any failure
    (no broker, fetch error, insufficient data) returns UNKNOWN and never
    raises — this must never be able to block a scan job.
    """
    now = datetime.now(IST)
    if _cache["result"] is not None and _cache["at"] is not None:
        if (now - _cache["at"]).total_seconds() < _CACHE_MINUTES * 60:
            return _cache["result"]

    result = _compute_regime(broker)
    _cache["result"] = result
    _cache["at"] = now
    return result


def _compute_regime(broker) -> Dict:
    try:
        if broker is None:
            from services.scheduler_service import _get_active_broker
            broker = _get_active_broker()
        if broker is None:
            return {"regime": "UNKNOWN", "reason": "no authenticated broker"}

        candles = broker.fetch_historical(NIFTY50_TOKEN, "day", 120)
        if not candles or len(candles) < 60:
            return {"regime": "UNKNOWN", "reason": "insufficient Nifty history"}

        import pandas as pd
        from services.technical_service import build_dataframe
        df = build_dataframe(candles)

        sma50 = df["close"].rolling(50).mean()
        if sma50.isna().iloc[-1] or sma50.isna().iloc[-11]:
            return {"regime": "UNKNOWN", "reason": "insufficient SMA50 history"}

        close = float(df["close"].iloc[-1])
        sma_now = float(sma50.iloc[-1])
        sma_10d_ago = float(sma50.iloc[-11])
        slope_pct = (sma_now - sma_10d_ago) / sma_10d_ago * 100 if sma_10d_ago else 0.0
        pct_from_sma = (close - sma_now) / sma_now * 100 if sma_now else 0.0

        if close > sma_now and slope_pct > 0:
            regime = "BULL"
        elif close < sma_now and slope_pct < 0:
            regime = "BEAR"
        else:
            regime = "NEUTRAL"

        return {
            "regime": regime,
            "close": round(close, 2),
            "sma50": round(sma_now, 2),
            "slope_pct": round(slope_pct, 2),
            "pct_from_sma50": round(pct_from_sma, 2),
        }
    except Exception as e:
        logger.warning(f"[REGIME] Could not compute Nifty regime: {e}")
        return {"regime": "UNKNOWN", "reason": str(e)}
