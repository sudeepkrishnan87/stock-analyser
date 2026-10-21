"""
Reactive + periodic Zerodha auth-health monitoring.

settings.is_authenticated() is deliberately left as a cheap bool(token) check
(see config.py) — it has 13 call-sites across the codebase, including a
15-minute scheduler loop and /api/health, so it stays that way. This module
is what makes that check actually trustworthy in practice:

  - brokers.zerodha._on_token_rejected() calls on_token_invalidated() the
    instant any real API call proves the token is dead (via kiteconnect's
    session_expiry_hook) — so the token clears itself immediately instead
    of lying until someone notices.
  - job_token_heartbeat (scheduler_service.py) does a light proactive check
    twice an hour during market hours as a backstop.

Built for the 2026-10-21 incident: every scan silently failed for 4+ hours
while /api/health kept reporting authenticated: true.
"""

import logging
import threading
from datetime import datetime, date
from typing import Optional

import pytz

from config import settings
from services import alert_service

logger = logging.getLogger(__name__)
IST = pytz.timezone("Asia/Kolkata")

_lock = threading.Lock()
_state = {
    "last_invalidated_at": None,
    "last_verified_at": None,
    "last_alert_at": None,
    "relogin_attempts_today": 0,
    "relogin_attempts_date": None,
    "last_relogin_at": None,
}

_ALERT_THROTTLE_MINUTES = 30
_MAX_RELOGIN_ATTEMPTS_PER_DAY = 3
_RELOGIN_COOLDOWN_MINUTES = 30


def _now() -> datetime:
    return datetime.now(IST)


def get_status() -> dict:
    """Snapshot for /api/health — ISO strings, never raw datetimes."""
    with _lock:
        snap = dict(_state)
    for key in ("last_invalidated_at", "last_verified_at"):
        if snap[key] is not None:
            snap[key] = snap[key].isoformat()
    snap.pop("last_alert_at", None)
    snap.pop("relogin_attempts_date", None)
    if snap.get("last_relogin_at") is not None:
        snap["last_relogin_at"] = snap["last_relogin_at"].isoformat()
    return snap


def _should_alert() -> bool:
    last = _state["last_alert_at"]
    if last is None:
        return True
    return (_now() - last).total_seconds() >= _ALERT_THROTTLE_MINUTES * 60


def _open_positions_summary() -> str:
    try:
        from services import trading_service
        positions = trading_service.get_state().positions
        if not positions:
            return "No open positions right now."
        lines = [
            f"  {sym}: {p.direction} {p.quantity} @ ₹{p.entry_price} — stop ₹{p.stop_loss}"
            for sym, p in positions.items()
        ]
        return "Open positions NOT being monitored until re-auth:\n" + "\n".join(lines)
    except Exception as e:
        return f"(Could not list open positions: {e})"


def on_token_invalidated(source: str):
    """
    Called the instant a real broker call proves the stored token is dead.
    Alerts (throttled) and kicks off a background auto-relogin attempt —
    never does slow work on the caller's thread, since this can fire from
    inside any broker call, including ones made from a request handler.
    """
    with _lock:
        _state["last_invalidated_at"] = _now()
        should_alert = _should_alert()
        if should_alert:
            _state["last_alert_at"] = _now()

    if should_alert:
        try:
            alert_service.send_alert(
                "\U0001f534 Jarvis: Zerodha logged out mid-day",
                f"Zerodha rejected the active session (source: {source}).\n"
                f"Trading/scanning is paused until re-authenticated.\n\n"
                f"{_open_positions_summary()}\n\n"
                f"Attempting automatic re-login now — you'll get a follow-up "
                f"alert on success or failure. If this doesn't resolve itself "
                f"shortly, log in manually: /api/auth/login-url",
                via_email=True, via_whatsapp=True,
            )
        except Exception as e:
            logger.error(f"[AUTH] Could not send token-invalidated alert: {e}")

    threading.Thread(target=_attempt_relogin, daemon=True).start()


def _can_attempt_relogin() -> bool:
    """
    Caps automatic re-login attempts (3/day, 30 min apart) — repeated bad
    password+TOTP attempts risk an account-level lockout on Zerodha's side,
    which would be strictly worse than just waiting for manual auth.
    """
    today = date.today()
    with _lock:
        if _state["relogin_attempts_date"] != today:
            _state["relogin_attempts_date"] = today
            _state["relogin_attempts_today"] = 0
        if _state["relogin_attempts_today"] >= _MAX_RELOGIN_ATTEMPTS_PER_DAY:
            return False
        last = _state["last_relogin_at"]
        if last and (_now() - last).total_seconds() < _RELOGIN_COOLDOWN_MINUTES * 60:
            return False
        _state["relogin_attempts_today"] += 1
        _state["last_relogin_at"] = _now()
        return True


def _attempt_relogin():
    if not _can_attempt_relogin():
        logger.warning("[AUTH] Skipping auto-relogin attempt — rate-limited (daily cap or cooldown).")
        return

    from services.auto_auth_service import auto_login_zerodha_sync
    success, message = auto_login_zerodha_sync()

    if not success:
        logger.error(f"[AUTH] Auto-relogin attempt failed: {message}")
        try:
            alert_service.send_alert(
                "\U0001f534 Jarvis: Zerodha auto-relogin failed",
                f"{message}\n\nManual auth needed: /api/auth/login-url",
                via_email=True, via_whatsapp=False,
            )
        except Exception as e:
            logger.error(f"[AUTH] Could not send relogin-failure alert: {e}")
        return

    # A "successful" login can still hand back a token that doesn't actually
    # work (the exact failure mode this module exists to catch) — verify
    # with one real call before telling anyone it's fixed.
    if verify_now():
        logger.info("[AUTH] Auto-relogin succeeded and verified live.")
        try:
            alert_service.send_alert(
                "✅ Jarvis: Zerodha re-authenticated",
                "Auto-relogin succeeded after the earlier logout — trading/scanning resumed.",
                via_email=True, via_whatsapp=True,
            )
        except Exception as e:
            logger.error(f"[AUTH] Could not send relogin-success alert: {e}")
    else:
        logger.error("[AUTH] Auto-relogin reported success but the follow-up live check still failed.")


def verify_now() -> bool:
    """
    One cheap, real call to Zerodha to confirm the stored token actually
    works right now — not just that *some* token string is present. Reuses
    get_available_funds() since every sizing/trading path already depends
    on it being correct anyway; no new broker method needed. A failure here
    naturally re-enters on_token_invalidated() via the session_expiry_hook,
    so this function doesn't need to handle that itself.
    """
    if not settings.is_authenticated():
        return False
    try:
        from brokers.zerodha import ZerodhaBroker
        ZerodhaBroker().get_available_funds()
        with _lock:
            _state["last_verified_at"] = _now()
        return True
    except Exception as e:
        logger.warning(f"[AUTH] Live verification call failed: {e}")
        return False
