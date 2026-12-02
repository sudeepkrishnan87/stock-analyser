"""
Alert service: sends Email (SMTP) and WhatsApp (Twilio) notifications.

Email uses smtplib with TLS — works with Gmail App Passwords.
WhatsApp uses Twilio's WhatsApp Business sandbox.

Setup for Gmail:
  1. Enable 2-FA on your Google account.
  2. Create an App Password at myaccount.google.com/apppasswords.
  3. Set EMAIL_SENDER and EMAIL_PASSWORD in .env.

Setup for WhatsApp (Twilio sandbox):
  1. Sign up at twilio.com, go to Messaging > Try it Out > Send a WhatsApp message.
  2. From your phone, send the join code to the Twilio sandbox number.
  3. Set TWILIO_ACCOUNT_SID, TWILIO_AUTH_TOKEN, TWILIO_WHATSAPP_FROM, TWILIO_WHATSAPP_TO in .env.
"""

import re
import smtplib
import logging
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
from datetime import datetime
from typing import Dict, List, Optional

import pytz

from config import settings

logger = logging.getLogger(__name__)
IST = pytz.timezone("Asia/Kolkata")


# ── In-memory alert history (last 200 alerts) ─────────────────────────────────
_alert_history: List[Dict] = []


def _now_ist() -> str:
    return datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S IST")


# ─────────────────────────────────────────────────────────────────────────────
# Email
# ─────────────────────────────────────────────────────────────────────────────

_URL_RE = re.compile(r"(https?://\S+)")


def _linkify_for_html(text: str) -> str:
    """
    Turn any bare https?:// URL in the plain-text body into a tappable button
    for the HTML email — this is how the approve/reject links (see
    signal_service.build_action_links) become real one-click buttons instead
    of raw pasted text. Recognized by the "/approve"/"/reject" path segment
    those links always carry; anything else just becomes a plain link.
    """
    def _render(match: "re.Match") -> str:
        url = match.group(1)
        if "/reject?" in url:
            return (
                f'<a href="{url}" style="display:inline-block;background:#dc2626;color:#fff;'
                f'padding:8px 18px;border-radius:6px;text-decoration:none;font-weight:bold;'
                f'font-family:Arial,sans-serif;font-size:13px;margin:4px 6px 4px 0;">❌ Reject</a>'
            )
        if "/approve?" in url:
            return (
                f'<a href="{url}" style="display:inline-block;background:#16a34a;color:#fff;'
                f'padding:8px 18px;border-radius:6px;text-decoration:none;font-weight:bold;'
                f'font-family:Arial,sans-serif;font-size:13px;margin:4px 6px 4px 0;">✅ Approve</a>'
            )
        return f'<a href="{url}" style="color:#60a5fa;">{url}</a>'
    return _URL_RE.sub(_render, text)


def _build_email_html(subject: str, body: str) -> str:
    return f"""
    <html><body style="font-family:Arial,sans-serif;max-width:600px;margin:0 auto;">
    <div style="background:#1a1a2e;color:#eee;padding:20px;border-radius:8px;">
      <h2 style="color:#f0c040;margin-top:0;">📈 Stock Alert — {_now_ist()}</h2>
      <h3 style="color:#fff;border-bottom:1px solid #444;padding-bottom:8px;">{subject}</h3>
      <div style="background:#16213e;padding:15px;border-radius:6px;white-space:pre-wrap;
                  font-family:monospace;font-size:14px;line-height:1.6;">{_linkify_for_html(body)}</div>
      <p style="color:#888;font-size:12px;margin-top:20px;">
        Sent by Stock Analyser AI | Trade at your own risk.
      </p>
    </div></body></html>
    """


def send_email(subject: str, body: str) -> bool:
    if not all([settings.EMAIL_SENDER, settings.EMAIL_PASSWORD, settings.EMAIL_RECIPIENT]):
        logger.warning("Email credentials not configured. Skipping email alert.")
        return False
    try:
        msg = MIMEMultipart("alternative")
        msg["Subject"] = f"[StockBot] {subject}"
        msg["From"] = settings.EMAIL_SENDER
        msg["To"] = settings.EMAIL_RECIPIENT
        msg.attach(MIMEText(body, "plain"))
        msg.attach(MIMEText(_build_email_html(subject, body), "html"))

        with smtplib.SMTP(settings.SMTP_HOST, settings.SMTP_PORT) as smtp:
            smtp.ehlo()
            smtp.starttls()
            smtp.login(settings.EMAIL_SENDER, settings.EMAIL_PASSWORD)
            smtp.sendmail(settings.EMAIL_SENDER, settings.EMAIL_RECIPIENT, msg.as_string())
        logger.info(f"Email alert sent: {subject}")
        return True
    except Exception as e:
        logger.error(f"Email send failed: {e}")
        return False


# ─────────────────────────────────────────────────────────────────────────────
# WhatsApp (Twilio)
# ─────────────────────────────────────────────────────────────────────────────

def send_whatsapp(message: str) -> bool:
    if not all([settings.TWILIO_ACCOUNT_SID, settings.TWILIO_AUTH_TOKEN, settings.TWILIO_WHATSAPP_TO]):
        logger.warning("Twilio credentials not configured. Skipping WhatsApp alert.")
        return False
    try:
        from twilio.rest import Client
        client = Client(settings.TWILIO_ACCOUNT_SID, settings.TWILIO_AUTH_TOKEN)
        client.messages.create(
            body=message,
            from_=settings.TWILIO_WHATSAPP_FROM,
            to=settings.TWILIO_WHATSAPP_TO,
        )
        logger.info("WhatsApp alert sent.")
        return True
    except ImportError:
        logger.error("twilio package not installed. Run: pip install twilio")
        return False
    except Exception as e:
        logger.error(f"WhatsApp send failed: {e}")
        return False


# ─────────────────────────────────────────────────────────────────────────────
# Unified alert dispatcher
# ─────────────────────────────────────────────────────────────────────────────

def send_alert(subject: str, body: str, via_email: bool = True, via_whatsapp: bool = True) -> Dict:
    """Send alert via configured channels. Returns status dict."""
    _alert_history.append({
        "timestamp": _now_ist(),
        "subject": subject,
        "body": body,
    })
    if len(_alert_history) > 200:
        _alert_history.pop(0)

    results = {}
    if via_email:
        results["email"] = send_email(subject, body)
    if via_whatsapp:
        wa_msg = f"*{subject}*\n\n{body}\n\n_{_now_ist()}_"
        results["whatsapp"] = send_whatsapp(wa_msg)
    return results


def get_alert_history() -> List[Dict]:
    return list(reversed(_alert_history))


# ─────────────────────────────────────────────────────────────────────────────
# Pre-built alert formatters
# ─────────────────────────────────────────────────────────────────────────────

def format_quantity_line(estimate: Optional[Dict]) -> str:
    """
    One line showing how many shares the 2%-risk sizing formula would buy
    right now — see trading_service.estimate_quantity(). Falls back to a
    clearly-labeled hypothetical ₹10,000 balance if real funds aren't
    available, rather than silently showing 0.
    """
    if not estimate:
        return ""
    qty = estimate.get("quantity", 0)
    investment = estimate.get("investment", 0)
    funds = estimate.get("available_funds", 0)
    if estimate.get("is_hypothetical"):
        return f"   Est. Qty  : {qty} shares (₹{investment:,.0f}) — hypothetical @ ₹{funds:,.0f} balance, no live funds found"
    line = f"   Est. Qty  : {qty} shares (₹{investment:,.0f}) @ 2% risk, ₹{funds:,.0f} available"
    breakdown = estimate.get("sizing_breakdown")
    if qty == 0 and breakdown and breakdown.get("additional_funds_needed"):
        line += (
            f"\n   💰 Top up ₹{breakdown['additional_funds_needed']:,.0f} to afford at least 1 share "
            f"at this price ({breakdown.get('shortfall_reason', 'funds cap')})."
        )
    return line


def format_context_lines(sig) -> List[str]:
    """
    "The Lookout" — surfaces any sector-concentration/market-regime warnings
    recorded on a PendingSignal (see signal_service.add_pending_signal),
    right in the alert body. Never blocks the signal itself; this is purely
    "here's context, you decide" — matching that these are warnings, not
    hard gates (see market_regime_service's module docstring for why).
    """
    warnings = getattr(sig, "warnings", None)
    if not warnings:
        return []
    return [f"   ⚠️  {w}" for w in warnings]


def format_action_lines(action_links: Optional[Dict[str, str]]) -> List[str]:
    """
    Shared two-line "approve/reject" block appended to any alert body that has
    a pending signal behind it. Kept as one function so every scan job (and the
    HTML linkifier above, which recognizes these URLs by their /approve or
    /reject path segment) formats it identically.
    """
    if not action_links:
        return []
    return [
        f"   ✅ APPROVE: {action_links['approve']}",
        f"   ❌ REJECT:  {action_links['reject']}",
    ]


def alert_breakout(
    symbol: str, signal: Dict, fundamentals: Optional[Dict] = None,
    action_links: Optional[Dict[str, str]] = None,
    quantity_estimate: Optional[Dict] = None,
) -> Dict:
    sig_type = signal.get("signal_type", "SIGNAL")
    direction = signal.get("direction", "")
    emoji = "🚀" if direction == "BULLISH" else "📉"

    lines = [
        f"{emoji} {sig_type} — {symbol}",
        f"{'─' * 40}",
        f"Price       : ₹{signal.get('current_price', 0):.2f}",
        f"Trendline   : ₹{signal.get('trendline_value', 0):.2f}",
        f"Break %     : {signal.get('breakout_pct', 0):.2f}%",
        f"Volume      : {signal.get('volume_ratio', 0):.1f}x average  ✅" if signal.get("volume_confirmed") else f"Volume      : {signal.get('volume_ratio', 0):.1f}x average",
        f"",
        f"Entry       : ₹{signal.get('suggested_entry', 0):.2f}",
        f"Stop Loss   : ₹{signal.get('suggested_sl', 0):.2f}",
        f"Target      : ₹{signal.get('suggested_target', 0):.2f}",
        f"R:R Ratio   : 1:{signal.get('rr_ratio', 0):.1f}",
    ]

    if quantity_estimate:
        lines.append(format_quantity_line(quantity_estimate))

    if fundamentals:
        lines += [
            f"",
            f"── Fundamentals ──",
            f"PE Ratio    : {fundamentals.get('pe_ratio', 'N/A')}",
            f"EBITDA Mgn  : {fundamentals.get('ebitda_margin_pct', 'N/A')}%",
            f"Fund Score  : {fundamentals.get('fundamental_score', 'N/A')}/100 ({fundamentals.get('fundamental_grade', 'N/A')})",
        ]

    if action_links:
        lines += ["", ""] + format_action_lines(action_links)

    body = "\n".join(lines)
    return send_alert(f"{emoji} {sig_type}: {symbol}", body)


def alert_trade_executed(symbol: str, action: str, quantity: int, price: float, order_id: str) -> Dict:
    emoji = "✅" if action == "BUY" else "🔴"
    body = (
        f"{emoji} {action} ORDER EXECUTED\n"
        f"{'─' * 40}\n"
        f"Symbol   : {symbol}\n"
        f"Quantity : {quantity} shares\n"
        f"Price    : ₹{price:.2f}\n"
        f"Value    : ₹{quantity * price:,.2f}\n"
        f"Order ID : {order_id}\n"
    )
    return send_alert(f"{emoji} {action}: {symbol} @ ₹{price:.2f}", body)


def alert_exit_failed(symbol: str, reason: str, ltp: float, entry_price: float, error: str) -> Dict:
    """
    Fired every time a broker exit order is rejected — e.g. Zerodha's CDSL
    delivery-authorisation requirement (added 2026-08-19, after NTPC sat
    unprotected below its stop-loss for 5 trading days with the scheduler
    silently logging "Position exited" on every failed attempt). Unlike
    alert_stop_loss_hit/alert_target_hit, this fires on every single retry
    while the position remains stuck — noisy by design, since silence is
    what let the 5-day gap go unnoticed in the first place.
    """
    body = (
        f"⚠️ EXIT FAILED — {symbol} still OPEN\n"
        f"{'─' * 40}\n"
        f"Exit reason  : {reason}\n"
        f"Entry        : ₹{entry_price:.2f}\n"
        f"Current price: ₹{ltp:.2f}\n"
        f"Broker error : {error}\n"
        f"\nThe position was NOT closed — it remains open and unprotected. "
        f"This will keep retrying every 15 minutes; if it keeps failing, "
        f"check the broker error above (a CDSL/DDPI authorisation issue "
        f"needs a one-time fix on your Zerodha account — see docs/TRADING_LOGIC.md) "
        f"or exit manually from the Zerodha app."
    )
    return send_alert(f"⚠️ EXIT FAILED: {symbol} still open ({reason})", body)


def alert_stop_loss_hit(symbol: str, entry_price: float, sl_price: float, loss_pct: float) -> Dict:
    body = (
        f"🛑 STOP LOSS HIT — {symbol}\n"
        f"{'─' * 40}\n"
        f"Entry    : ₹{entry_price:.2f}\n"
        f"SL Hit   : ₹{sl_price:.2f}\n"
        f"Loss     : {loss_pct:.2f}%\n"
        f"\nPosition closed to protect capital."
    )
    return send_alert(f"🛑 SL HIT: {symbol} (-{loss_pct:.2f}%)", body)


def alert_target_hit(symbol: str, entry_price: float, target_price: float, gain_pct: float) -> Dict:
    body = (
        f"🎯 TARGET HIT — {symbol}\n"
        f"{'─' * 40}\n"
        f"Entry    : ₹{entry_price:.2f}\n"
        f"Target   : ₹{target_price:.2f}\n"
        f"Gain     : +{gain_pct:.2f}%\n"
        f"\nBooking profit. Excellent trade!"
    )
    return send_alert(f"🎯 TARGET: {symbol} (+{gain_pct:.2f}%)", body)


def alert_partial_target_hit(
    symbol: str, entry_price: float, exit_price: float, gain_pct: float,
    qty_closed: int, qty_remaining: int, new_stop_loss: float,
) -> Dict:
    body = (
        f"🎯 TARGET HIT — {symbol} (partial)\n"
        f"{'─' * 40}\n"
        f"Entry       : ₹{entry_price:.2f}\n"
        f"Exit        : ₹{exit_price:.2f}\n"
        f"Gain        : +{gain_pct:.2f}%\n"
        f"Booked      : {qty_closed} shares\n"
        f"Runner      : {qty_remaining} shares still open\n"
        f"New SL      : ₹{new_stop_loss:.2f} (moved to protect the runner)\n"
        f"\nHalf the profit is locked in. Letting the rest run."
    )
    return send_alert(f"🎯 PARTIAL TARGET: {symbol} (+{gain_pct:.2f}%, {qty_remaining} left)", body)


def alert_breakeven_stop_hit(symbol: str, entry_price: float, exit_price: float, pnl: float) -> Dict:
    """
    The runner half (after a partial-target exit) got stopped at or above
    its breakeven-protected floor — distinct from alert_stop_loss_hit,
    which is a loss. This is a capital-protected close on a trade that
    already banked a win on its first half.
    """
    body = (
        f"🛡️ RUNNER STOPPED (protected) — {symbol}\n"
        f"{'─' * 40}\n"
        f"Entry    : ₹{entry_price:.2f}\n"
        f"Exit     : ₹{exit_price:.2f}\n"
        f"P&L      : ₹{pnl:+.2f} on this half\n"
        f"\nThe runner's trail caught it — capital was already protected "
        f"after the first half booked its profit."
    )
    return send_alert(f"🛡️ RUNNER STOPPED: {symbol} (₹{pnl:+.2f})", body)


def alert_abnormal_gap_paused(symbol: str, old_price: float, new_price: float, gap_pct: float, direction: str) -> Dict:
    """
    Fired the instant monitor_positions() sees a price move too large to be
    real organic movement between two checks — built after a 2026-11-30
    Tech Mahindra 1:1 bonus issue halved the price overnight and the old
    code sold at a logged "-50% stop-loss" that was actually flat (-0.12%)
    once the bonus was accounted for. No order gets placed until a human
    reviews this — see trading_service.resume_monitoring().
    """
    body = (
        f"⏸️ AUTO-EXIT PAUSED — {symbol} ({direction})\n"
        f"{'─' * 40}\n"
        f"Last known price : ₹{old_price:.2f}\n"
        f"Now               : ₹{new_price:.2f}\n"
        f"Moved             : {gap_pct:.1f}% in one check — far beyond normal movement\n"
        f"\nThis almost never happens organically. Likely causes:\n"
        f"  • A bonus issue or stock split (check NSE corporate actions / recent news "
        f"for {symbol} — if the share count changed, the price is SUPPOSED to move "
        f"like this, it isn't a real gain/loss)\n"
        f"  • A demerger, buyback, or other corporate action\n"
        f"  • A data glitch\n"
        f"\nNo exit order has been placed. Jarvis will NOT auto-sell this position "
        f"until you review and resume it — adjust the stop-loss/target/quantity first "
        f"if you confirm a split/bonus (POST /api/trading/positions/{symbol}/resume-monitoring)."
    )
    return send_alert(f"⏸️ PAUSED: {symbol} moved {gap_pct:.0f}% — needs your review", body, via_email=True, via_whatsapp=True)


def alert_daily_report(report: Dict) -> Dict:
    pnl = report.get("daily_pnl", 0)
    emoji = "📈" if pnl >= 0 else "📉"
    body = (
        f"{emoji} DAILY TRADING REPORT\n"
        f"{'─' * 40}\n"
        f"Date         : {report.get('date', _now_ist())}\n"
        f"Capital      : ₹{report.get('capital', 0):,.2f}\n"
        f"Daily P&L    : ₹{pnl:+,.2f} ({report.get('daily_pnl_pct', 0):+.2f}%)\n"
        f"MTD P&L      : ₹{report.get('mtd_pnl', 0):+,.2f} ({report.get('mtd_pnl_pct', 0):+.2f}%)\n"
        f"QTD P&L      : ₹{report.get('qtd_pnl', 0):+,.2f} ({report.get('qtd_pnl_pct', 0):+.2f}%)\n"
        f"Open Pos.    : {report.get('open_positions', 0)}\n"
        f"Trades Today : {report.get('trades_today', 0)}\n"
        f"Win Rate     : {report.get('win_rate', 0):.1f}%\n"
    )
    return send_alert(f"{emoji} Daily Report | P&L: ₹{pnl:+,.2f}", body)
