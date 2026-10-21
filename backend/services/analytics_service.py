"""
ScoreKeeper — turns closed_trades into actual evidence instead of guesses.

Computed on demand from trading_service.get_state().closed_trades every
call — no separate persisted file. trades.json is already the single
source of truth for this data, and at current/foreseeable trade volumes
recomputing is trivially fast (see docs/enrichment.md item #11, which this
implements).

The one correctness wrinkle that actually matters: a partial-target exit
writes TWO ClosedTrade rows (the booked half, then the runner) that share
the same (symbol, entry_time). Counting rows instead of trades silently
inflates the trade count and corrupts win-rate — every function here groups
by (symbol, entry_time) first, so a split trade is counted once, with its
R-multiple computed from the COMBINED P&L over the ORIGINAL risk (risk_amount
is copied unchanged onto every leg at entry time, so any leg's value is the
right denominator).

With only a handful of real trades so far, none of these numbers are
statistically reliable yet — _wilson_ci and the INSUFFICIENT/LOW/OK sample
labels exist specifically so a 3-trade bucket never gets presented as if it
were a confident result.
"""

import math
import logging
from collections import defaultdict
from datetime import datetime, timedelta
from typing import Dict, List, Optional

import pytz

logger = logging.getLogger(__name__)
IST = pytz.timezone("Asia/Kolkata")


def _score_band_label(score: float) -> str:
    if score < 60: return "<60"
    if score < 70: return "60-69"
    if score < 80: return "70-79"
    if score < 90: return "80-89"
    return "90+"


def _group_trades(closed_trades: List, lookback_days: Optional[int] = None) -> List[Dict]:
    """
    Groups ClosedTrade rows by (symbol, entry_time) — a partial-exit trade's
    two legs share both fields exactly, so this reunites them into one
    logical trade before any statistic touches them.
    """
    from services import sector_service

    cutoff = None
    if lookback_days is not None:
        cutoff = datetime.now(IST) - timedelta(days=lookback_days)

    groups: Dict[tuple, list] = defaultdict(list)
    for t in closed_trades:
        groups[(t.symbol, t.entry_time)].append(t)

    trades = []
    for (symbol, entry_time), legs in groups.items():
        try:
            entry_dt = datetime.fromisoformat(entry_time)
            if entry_dt.tzinfo is None:
                entry_dt = IST.localize(entry_dt)
        except Exception:
            entry_dt = None
        if cutoff is not None and entry_dt is not None and entry_dt < cutoff:
            continue

        legs_sorted = sorted(legs, key=lambda l: l.exit_time)
        first = legs_sorted[0]
        last = legs_sorted[-1]

        pnl = sum(l.pnl for l in legs_sorted)
        risk = first.risk_amount or 0.0
        R = (pnl / risk) if risk > 0.01 else None

        if R is None:
            outcome = "SCRATCH"
        elif R > 0.1:
            outcome = "WIN"
        elif R < -0.1:
            outcome = "LOSS"
        else:
            outcome = "SCRATCH"

        reached_target = any(l.exit_reason in ("TARGET_HIT", "PARTIAL_TARGET_50PCT") for l in legs_sorted)

        peak = max((l.peak_price for l in legs_sorted if l.peak_price), default=0.0)
        initial_risk_per_share = abs(first.entry_price - first.initial_stop_loss) if first.initial_stop_loss else None
        mfe_R = None
        if peak and initial_risk_per_share and initial_risk_per_share > 0.01:
            mfe = (peak - first.entry_price) if first.direction == "LONG" else (first.entry_price - peak)
            mfe_R = mfe / initial_risk_per_share

        sector = first.sector or sector_service.get_sector(symbol)

        trades.append({
            "symbol": symbol,
            "entry_time": entry_time,
            "exit_time": last.exit_time,
            "direction": first.direction,
            "trade_type": first.trade_type,
            "source": first.source,
            "signal_score": first.signal_score,
            "score_band": _score_band_label(first.signal_score),
            "sector": sector,
            "market_regime": first.market_regime,
            "pnl": round(pnl, 2),
            "risk": round(risk, 2),
            "R": round(R, 3) if R is not None else None,
            "outcome": outcome,
            "reached_target": reached_target,
            "mfe_R": round(mfe_R, 3) if mfe_R is not None else None,
            "exit_reason": last.exit_reason,
            "legs": len(legs_sorted),
        })
    return trades


def _wilson_ci(wins: int, n: int, z: float = 1.96) -> tuple:
    """95% Wilson score interval — far more honest than a naive normal
    approximation at the small sample sizes this app actually has."""
    if n == 0:
        return (0.0, 0.0)
    p = wins / n
    denom = 1 + z**2 / n
    center = (p + z**2 / (2 * n)) / denom
    margin = (z * math.sqrt(p * (1 - p) / n + z**2 / (4 * n**2))) / denom
    return (round(max(0.0, center - margin) * 100, 1), round(min(1.0, center + margin) * 100, 1))


def _sample_label(n: int) -> str:
    if n < 5:
        return "INSUFFICIENT"
    if n < 15:
        return "LOW"
    return "OK"


def _compute_stats(trades: List[Dict]) -> Dict:
    n = len(trades)
    if n == 0:
        return {
            "n": 0, "wins": 0, "losses": 0, "scratches": 0,
            "win_rate_pct": None, "win_rate_ci_95": None,
            "avg_win_R": None, "avg_loss_R": None, "expectancy_R": None,
            "profit_factor": None, "total_pnl": 0.0,
            "target_hit_rate_pct": None, "avg_mfe_R": None,
            "sample": "INSUFFICIENT",
        }

    wins = [t for t in trades if t["outcome"] == "WIN"]
    losses = [t for t in trades if t["outcome"] == "LOSS"]
    scratches = [t for t in trades if t["outcome"] == "SCRATCH"]
    decided = len(wins) + len(losses)  # scratches excluded from the win-rate denominator

    win_rate_pct = round(len(wins) / decided * 100, 1) if decided > 0 else None
    ci = _wilson_ci(len(wins), decided) if decided > 0 else None

    r_values = [t["R"] for t in trades if t["R"] is not None]
    win_Rs = [t["R"] for t in wins if t["R"] is not None]
    loss_Rs = [t["R"] for t in losses if t["R"] is not None]

    gross_won = sum(t["pnl"] for t in trades if t["pnl"] > 0)
    gross_lost = abs(sum(t["pnl"] for t in trades if t["pnl"] < 0))

    mfe_values = [t["mfe_R"] for t in trades if t["mfe_R"] is not None]

    return {
        "n": n, "wins": len(wins), "losses": len(losses), "scratches": len(scratches),
        "win_rate_pct": win_rate_pct,
        "win_rate_ci_95": {"low": ci[0], "high": ci[1]} if ci else None,
        "avg_win_R": round(sum(win_Rs) / len(win_Rs), 3) if win_Rs else None,
        "avg_loss_R": round(sum(loss_Rs) / len(loss_Rs), 3) if loss_Rs else None,
        "expectancy_R": round(sum(r_values) / len(r_values), 3) if r_values else None,
        "profit_factor": round(gross_won / gross_lost, 2) if gross_lost > 0.01 else None,
        "total_pnl": round(sum(t["pnl"] for t in trades), 2),
        "target_hit_rate_pct": round(sum(1 for t in trades if t["reached_target"]) / n * 100, 1),
        "avg_mfe_R": round(sum(mfe_values) / len(mfe_values), 3) if mfe_values else None,
        "sample": _sample_label(n),
    }


def _breakdown_by(trades: List[Dict], key_fn) -> Dict[str, Dict]:
    groups = defaultdict(list)
    for t in trades:
        groups[key_fn(t) or "UNKNOWN"].append(t)
    return {k: _compute_stats(v) for k, v in groups.items()}


def get_analytics(lookback_days: Optional[int] = None) -> Dict:
    from services import trading_service
    closed = trading_service.get_state().closed_trades
    trades = _group_trades(closed, lookback_days=lookback_days)

    return {
        "lookback_days": lookback_days,
        "trade_count_raw_rows": len(closed),
        "trade_count_grouped": len(trades),
        "overall": _compute_stats(trades),
        "by_source": _breakdown_by(trades, lambda t: t["source"]),
        "by_direction": _breakdown_by(trades, lambda t: t["direction"]),
        "by_trade_type": _breakdown_by(trades, lambda t: t["trade_type"]),
        "by_score_band": _breakdown_by(trades, lambda t: t["score_band"]),
        "by_sector": _breakdown_by(trades, lambda t: t["sector"]),
        "by_symbol": _breakdown_by(trades, lambda t: t["symbol"]),
        "by_exit_reason": _breakdown_by(trades, lambda t: t["exit_reason"]),
    }


def get_memory(sector: Optional[str] = None, symbol: Optional[str] = None,
                lookback_days: int = 60, min_n: int = 5) -> Dict:
    """
    HOT (expectancy >= +0.3R) / COLD (<= -0.3R) / NEUTRAL / INSUFFICIENT
    (n < min_n). This is what a future signal could surface as "FINANCIALS:
    1W/3L last 60d, -0.4R (INSUFFICIENT)" — informational, never a block;
    see services/market_regime_service.py for why this app doesn't auto-gate
    on evidence this thin yet.
    """
    from services import trading_service
    closed = trading_service.get_state().closed_trades
    trades = _group_trades(closed, lookback_days=lookback_days)
    if sector:
        trades = [t for t in trades if t["sector"] == sector]
    if symbol:
        trades = [t for t in trades if t["symbol"] == symbol.upper()]

    stats = _compute_stats(trades)
    if stats["n"] < min_n:
        label = "INSUFFICIENT"
    elif stats["expectancy_R"] is not None and stats["expectancy_R"] >= 0.3:
        label = "HOT"
    elif stats["expectancy_R"] is not None and stats["expectancy_R"] <= -0.3:
        label = "COLD"
    else:
        label = "NEUTRAL"

    return {"label": label, "sector": sector, "symbol": symbol, "lookback_days": lookback_days, **stats}
