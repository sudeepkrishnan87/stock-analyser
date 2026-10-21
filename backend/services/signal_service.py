"""
Pending trade signals awaiting human approval.

Every scan job (premarket, intraday, swing) that finds a BUY/STRONG BUY with a
viable trade_suggestion queues it here instead of entering it automatically
(see docs/SECURITY.md — "no global paper-trading switch" finding). Nothing in
this module talks to a broker; approve_signal() is the only bridge into
trading_service.enter_trade(), and it only ever runs when a human calls it
explicitly via POST /api/signals/{id}/approve.

In-memory only, by design: even the longest-lived signals (swing, ~24h) don't
need to survive a process restart the way trades.json does.
"""

import hashlib
import hmac
import logging
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta
from typing import Dict, List, Optional

import pytz

from config import settings

logger = logging.getLogger(__name__)
IST = pytz.timezone("Asia/Kolkata")

# Default TTL for intraday signals — matches the 15-min scan cadence, i.e. a
# signal is expected to be superseded or acted on before the next tick.
SIGNAL_TTL_MINUTES = 20


@dataclass
class PendingSignal:
    id: str
    symbol: str
    signal: str
    signal_score: float
    entry: float
    stop_loss: float
    target: float
    rr_ratio: float
    trade_type: str            # INTRADAY | SWING — decides product (MIS/CNC) on approval
    source: str                # PREMARKET | INTRADAY | SWING — which scan found it
    breakout_signal: Optional[str]
    created_at: str
    expires_at: str
    status: str = "PENDING"   # PENDING | APPROVED | REJECTED | EXPIRED
    resolution: Optional[Dict] = None
    # How many shares the 2%-risk sizing formula would actually buy right now —
    # computed once at signal creation so email/WhatsApp and the Signals tab
    # always show the same number. See trading_service.estimate_quantity().
    est_quantity: int = 0
    est_investment: float = 0.0
    est_available_funds: float = 0.0
    est_is_hypothetical: bool = False
    est_sizing_breakdown: Optional[Dict] = None
    direction: str = "LONG"    # LONG | SHORT — SHORT is always INTRADAY (see trading_service.enter_trade)
    # "The Lookout" — informational, never blocks the signal from queuing
    # (a position might close before this gets approved either way). sector
    # feeds the sector-concentration cap at approval time; market_regime is
    # the Nifty trend read at signal time; warnings surfaces either one
    # working against this signal, in plain language, before you approve.
    sector: str = ""
    market_regime: str = ""
    warnings: List[str] = field(default_factory=list)


_pending: Dict[str, PendingSignal] = {}


# ─────────────────────────────────────────────────────────────────────────────
# Email/WhatsApp one-click action links
#
# A mail or messaging app can't attach the X-API-Key header, so a plain link
# click needs its own, narrower authorization: an HMAC of the signal_id keyed
# on the same API_SECRET_KEY (one-way — leaking the token never reveals the
# key itself). It grants nothing beyond approving/rejecting that one specific,
# already-vetted signal, and only within its own TTL — approve_signal() and
# reject_signal() already refuse anything not still PENDING.
# ─────────────────────────────────────────────────────────────────────────────

def _action_token(signal_id: str) -> str:
    return hmac.new(settings.API_SECRET_KEY.encode(), signal_id.encode(), hashlib.sha256).hexdigest()[:24]


def verify_action_token(signal_id: str, token: str) -> bool:
    return bool(token) and hmac.compare_digest(token, _action_token(signal_id))


def build_action_links(signal_id: str) -> Dict[str, str]:
    base = settings.PUBLIC_APP_URL.rstrip("/")
    token = _action_token(signal_id)
    return {
        "approve": f"{base}/api/signals/email-action/{signal_id}/approve?token={token}",
        "reject": f"{base}/api/signals/email-action/{signal_id}/reject?token={token}",
    }


def add_pending_signal(
    symbol: str,
    signal: str,
    signal_score: float,
    trade_suggestion: dict,
    source: str = "INTRADAY",
    breakout_signal: Optional[str] = None,
    ttl_minutes: Optional[int] = None,
    direction: str = "LONG",
) -> PendingSignal:
    """Queue a signal for approval, replacing any still-pending one for the same symbol
    regardless of direction — never leave both a pending LONG and SHORT open on one symbol."""
    for sid, s in list(_pending.items()):
        if s.symbol == symbol and s.status == "PENDING":
            del _pending[sid]

    now = datetime.now(IST)
    ttl = ttl_minutes if ttl_minutes is not None else SIGNAL_TTL_MINUTES
    sig = PendingSignal(
        id=uuid.uuid4().hex[:10],
        symbol=symbol,
        signal=signal,
        signal_score=signal_score,
        entry=trade_suggestion["entry"],
        stop_loss=trade_suggestion["stop_loss"],
        target=trade_suggestion["target"],
        rr_ratio=trade_suggestion.get("rr_ratio", 0),
        trade_type=trade_suggestion.get("trade_type", "INTRADAY"),
        source=source,
        breakout_signal=breakout_signal,
        created_at=now.isoformat(),
        expires_at=(now + timedelta(minutes=ttl)).isoformat(),
        direction=direction,
    )

    from services import trading_service
    estimate = trading_service.estimate_quantity(sig.entry, sig.stop_loss)
    sig.est_quantity = estimate["quantity"]
    sig.est_investment = estimate["investment"]
    sig.est_available_funds = estimate["available_funds"]
    sig.est_is_hypothetical = estimate["is_hypothetical"]
    sig.est_sizing_breakdown = estimate.get("sizing_breakdown")

    # "The Lookout" — never blocks queuing, just informs. Wrapped defensively:
    # a sector/regime lookup failing must never stop a signal from reaching
    # the human who needs to see it.
    try:
        from services import sector_service, market_regime_service
        sig.sector = sector_service.get_sector(symbol)
        sig.market_regime = market_regime_service.get_regime().get("regime", "UNKNOWN")

        warnings: List[str] = []
        if sig.market_regime == "BEAR" and direction == "LONG":
            warnings.append(f"Nifty is in a BEAR trend — this LONG signal is going against the broader market.")
        elif sig.market_regime == "BULL" and direction == "SHORT":
            warnings.append(f"Nifty is in a BULL trend — this SHORT signal is going against the broader market.")
        cap_ok, cap_reason = trading_service.sector_cap_check(sig.sector, direction)
        if not cap_ok:
            warnings.append(f"Would be blocked at approval: {cap_reason}")
        sig.warnings = warnings
    except Exception as e:
        logger.warning(f"[SIGNALS] Could not compute Lookout context for {symbol}: {e}")

    _pending[sig.id] = sig
    logger.info(f"[SIGNALS] Queued {symbol} for approval ({source}, {signal}, score {signal_score})")
    return sig


def _expire_stale() -> None:
    now = datetime.now(IST)
    for s in _pending.values():
        if s.status == "PENDING" and datetime.fromisoformat(s.expires_at) < now:
            s.status = "EXPIRED"


def list_pending_signals() -> List[dict]:
    _expire_stale()
    return [asdict(s) for s in _pending.values() if s.status == "PENDING"]


def count_pending() -> int:
    _expire_stale()
    return sum(1 for s in _pending.values() if s.status == "PENDING")


def list_recent_resolved(limit: int = 20) -> List[dict]:
    """
    Signals that have already been approved/rejected/expired, most recent first —
    added 2026-09-21 so a rejection reason (and the sizing math behind it, see
    trading_service._position_size_breakdown) stays visible after the fact instead
    of only appearing once, transiently, on the approval click itself. Reuses the
    same in-memory _pending dict rather than a new store — resolved signals already
    sit there (see module docstring: in-memory only, doesn't survive a restart, and
    that's fine here for the same reason it's fine for pending ones).
    """
    _expire_stale()
    resolved = [s for s in _pending.values() if s.status != "PENDING"]
    resolved.sort(key=lambda s: s.created_at, reverse=True)
    return [asdict(s) for s in resolved[:limit]]


def approve_signal(signal_id: str) -> dict:
    from services import trading_service

    _expire_stale()
    sig = _pending.get(signal_id)
    if not sig:
        return {"status": "NOT_FOUND", "reason": "Signal not found."}
    if sig.status != "PENDING":
        return {"status": "ALREADY_RESOLVED", "reason": f"Signal already {sig.status.lower()}."}

    # Human-readable "why" for the trade book — prefer the specific breakout
    # description if there is one, otherwise summarize the score. Note: the
    # composite score's ceiling is ~130, not 100 (docs/TRADING_LOGIC.md §1).
    reason = sig.breakout_signal or f"{sig.signal} signal, score {sig.signal_score}/130"

    # SHORT is always intraday/MIS — retail can't hold a cash-equity short
    # overnight in India. trading_service.enter_trade() enforces this too;
    # forced here as well so the request it receives is never ambiguous.
    trade_type = "INTRADAY" if sig.direction == "SHORT" else sig.trade_type
    product = "MIS" if (sig.direction == "SHORT" or trade_type == "INTRADAY") else "CNC"

    result = trading_service.enter_trade(
        symbol=sig.symbol,
        direction=sig.direction,
        entry_price=sig.entry,
        stop_loss=sig.stop_loss,
        target=sig.target,
        trade_type=trade_type,
        product=product,
        signal_score=sig.signal_score,
        source=sig.source,
        reason=reason,
        sector=sig.sector,
        market_regime=sig.market_regime,
    )
    sig.status = "APPROVED"
    sig.resolution = result
    logger.info(f"[SIGNALS] Approved {sig.symbol}: {(result or {}).get('status')}")
    return result


def reject_signal(signal_id: str) -> dict:
    _expire_stale()
    sig = _pending.get(signal_id)
    if not sig:
        return {"status": "NOT_FOUND", "reason": "Signal not found."}
    if sig.status != "PENDING":
        return {"status": "ALREADY_RESOLVED", "reason": f"Signal already {sig.status.lower()}."}
    sig.status = "REJECTED"
    logger.info(f"[SIGNALS] Rejected {sig.symbol}")
    return {"status": "REJECTED", "symbol": sig.symbol}
