import os
import logging
from dotenv import load_dotenv

load_dotenv()

logger = logging.getLogger(__name__)

ENVIRONMENT = os.getenv("ENVIRONMENT", "development")   # development | production


def _aws_param(name: str, default: str = "") -> str:
    """
    In production, fetch secret from AWS Systems Manager Parameter Store.
    Falls back to environment variable / default in development.

    Parameters are stored as SecureString under /stockbot/<name>.
    e.g. /stockbot/KITE_API_KEY

    IAM role on EC2 must have ssm:GetParameter permission on /stockbot/* —
    no hardcoded AWS credentials needed (uses instance metadata).
    """
    env_val = os.getenv(name, "")
    if env_val:
        return env_val  # .env or environment variable takes priority

    if ENVIRONMENT != "production":
        return default

    try:
        import boto3
        ssm = boto3.client("ssm", region_name=os.getenv("AWS_REGION", "eu-north-1"))
        response = ssm.get_parameter(Name=f"/stockbot/{name}", WithDecryption=True)
        return response["Parameter"]["Value"]
    except Exception as e:
        logger.warning(f"Could not fetch /stockbot/{name} from Parameter Store: {e}")
        return default


class Settings:
    # ── Personal API key (restricts access to only you) ─────────────────────
    # Generate with: python -c "import secrets; print(secrets.token_urlsafe(32))"
    API_SECRET_KEY: str = _aws_param("API_SECRET_KEY")

    # ── Zerodha Kite ─────────────────────────────────────────────────────────
    KITE_API_KEY: str = _aws_param("KITE_API_KEY")
    KITE_API_SECRET: str = _aws_param("KITE_API_SECRET")
    KITE_REDIRECT_URL: str = _aws_param("KITE_REDIRECT_URL", "http://localhost:8000/api/auth/callback")
    # Auto-login credentials (optional — enables fully automated daily auth)
    ZERODHA_USER_ID: str = _aws_param("ZERODHA_USER_ID")
    ZERODHA_PASSWORD: str = _aws_param("ZERODHA_PASSWORD")
    ZERODHA_TOTP_SECRET: str = _aws_param("ZERODHA_TOTP_SECRET")

    # ── Fyers ────────────────────────────────────────────────────────────────
    FYERS_APP_ID: str = _aws_param("FYERS_APP_ID")
    FYERS_SECRET: str = _aws_param("FYERS_SECRET")
    FYERS_REDIRECT_URL: str = _aws_param("FYERS_REDIRECT_URL", "http://localhost:8000/api/auth/fyers/callback")

    # ── AI ───────────────────────────────────────────────────────────────────
    ANTHROPIC_API_KEY: str = _aws_param("ANTHROPIC_API_KEY")

    # ── Email Alerts (Gmail SMTP or any SMTP) ────────────────────────────────
    SMTP_HOST: str = os.getenv("SMTP_HOST", "smtp.gmail.com")
    SMTP_PORT: int = int(os.getenv("SMTP_PORT", "587"))
    EMAIL_SENDER: str = _aws_param("EMAIL_SENDER")
    EMAIL_PASSWORD: str = _aws_param("EMAIL_PASSWORD")
    EMAIL_RECIPIENT: str = _aws_param("EMAIL_RECIPIENT")

    # ── WhatsApp Alerts (Twilio) ─────────────────────────────────────────────
    TWILIO_ACCOUNT_SID: str = _aws_param("TWILIO_ACCOUNT_SID")
    TWILIO_AUTH_TOKEN: str = _aws_param("TWILIO_AUTH_TOKEN")
    TWILIO_WHATSAPP_FROM: str = os.getenv("TWILIO_WHATSAPP_FROM", "whatsapp:+14155238886")
    TWILIO_WHATSAPP_TO: str = _aws_param("TWILIO_WHATSAPP_TO")

    # ── Trade book backup (S3) ───────────────────────────────────────────────
    # Bucket lives in ap-south-1 (same region as the EC2 instance) — deliberately
    # NOT the eu-north-1 used for SSM params, see docs/DEPLOYMENT.md's region
    # mismatch note. Empty string disables backup (used in local dev).
    TRADE_BACKUP_BUCKET: str = os.getenv("TRADE_BACKUP_BUCKET", "jarvis-tradebook-backup-233903268134")
    TRADE_BACKUP_REGION: str = os.getenv("TRADE_BACKUP_REGION", "ap-south-1")

    # ── Trading Capital & Risk Management ────────────────────────────────────
    TRADING_CAPITAL: float = float(os.getenv("TRADING_CAPITAL", "100000"))   # ₹1,00,000 default
    MAX_RISK_PER_TRADE_PCT: float = float(os.getenv("MAX_RISK_PER_TRADE_PCT", "2.0"))   # 2% per trade
    MAX_PORTFOLIO_EXPOSURE_PCT: float = float(os.getenv("MAX_PORTFOLIO_EXPOSURE_PCT", "60.0"))  # 60% deployed
    DAILY_LOSS_LIMIT_PCT: float = float(os.getenv("DAILY_LOSS_LIMIT_PCT", "3.0"))   # Stop trading at 3% daily loss
    MAX_OPEN_POSITIONS: int = int(os.getenv("MAX_OPEN_POSITIONS", "5"))
    ACTIVE_BROKER: str = os.getenv("ACTIVE_BROKER", "zerodha")   # zerodha | fyers
    # Trade-history retention in TradeState.save() — was a hardcoded 500;
    # configurable so the ScoreKeeper memory doesn't silently start
    # forgetting trades once volume grows (see services/analytics_service.py).
    TRADE_HISTORY_CAP: int = int(os.getenv("TRADE_HISTORY_CAP", "5000"))

    # ── Exit mechanics ("Getaway Driver") ────────────────────────────────────
    # Minimum R:R enter_trade() will actually fill at — re-checked against
    # the live fill price, not just the signal's (possibly stale) entry
    # price. See docs/TRADING_LOGIC.md and the 2026-10 exit-mechanics review.
    MIN_RR: float = float(os.getenv("MIN_RR", "1.5"))
    # The old standalone trailing stop (armed at a flat +5% gain, trailing
    # 3% below peak) could fire *before* the real target was ever reached —
    # often undermining the MIN_RR gate itself. Disabled by default; flip to
    # restore the old behavior without a code change.
    PRE_TARGET_TRAIL_ENABLED: bool = os.getenv("PRE_TARGET_TRAIL_ENABLED", "false").lower() == "true"
    # If PRE_TARGET_TRAIL_ENABLED is false, an alternative (also off by
    # default): move the stop to breakeven once price has moved this many
    # multiples of the trade's own risk (R) in its favor, pre-target. 0 = off.
    BREAKEVEN_AT_R: float = float(os.getenv("BREAKEVEN_AT_R", "0"))
    # What happens at the original target: "PARTIAL_RUNNER" (book
    # PARTIAL_EXIT_FRACTION now, let the rest run with an R-based trail) or
    # "FULL" (close the whole position at target, simplest, fully capped at
    # exactly the designed R:R).
    TARGET_EXIT_MODE: str = os.getenv("TARGET_EXIT_MODE", "PARTIAL_RUNNER")
    PARTIAL_EXIT_FRACTION: float = float(os.getenv("PARTIAL_EXIT_FRACTION", "0.5"))
    # Post-target runner's trail, in multiples of the trade's own risk (R) —
    # never gives back more than RUNNER_LOCK_GIVEBACK_R below the target
    # once it's been reached, however far price goes from there.
    RUNNER_TRAIL_R: float = float(os.getenv("RUNNER_TRAIL_R", "1.0"))
    RUNNER_LOCK_GIVEBACK_R: float = float(os.getenv("RUNNER_LOCK_GIVEBACK_R", "0.5"))
    # Fallback only for a position that reached its partial exit *before*
    # this upgrade shipped (so it has no initial_risk_per_share to compute
    # an R-based trail from) — same flat-percent behavior as before.
    LEGACY_TRAIL_PCT: float = float(os.getenv("LEGACY_TRAIL_PCT", "3.0"))

    # ── Portfolio concentration ("Lookout") ──────────────────────────────────
    # Count-based, not percentage-based — a percentage cap breaks down at
    # small position counts (e.g. 1 of 5 slots filled = 20%, but the *next*
    # same-sector trade would already be 2 of 2 = 100%).
    MAX_POSITIONS_PER_SECTOR: int = int(os.getenv("MAX_POSITIONS_PER_SECTOR", "2"))

    # ── Corporate-action / data-glitch circuit breaker ───────────────────────
    # A single-tick price move at or beyond this percent (vs the previous
    # monitor_positions() check, every 5-15 min) pauses automatic exits for
    # that position instead of acting on it — built after a 2026-11-30 Tech
    # Mahindra 1:1 bonus issue halved the price overnight and the old code
    # sold at what it logged as a "-50% stop-loss" that was actually flat
    # (-0.12%) once the bonus is accounted for. No large/mid-cap NSE stock
    # organically moves this much between two 15-minute checks — it's a
    # bonus/split/corporate action or a data error, either way something a
    # human needs to look at before any order gets placed on it.
    ABNORMAL_GAP_PCT: float = float(os.getenv("ABNORMAL_GAP_PCT", "20.0"))

    # ── Screener / Watchlist ─────────────────────────────────────────────────
    DEFAULT_WATCHLIST: list = [
        "RELIANCE", "TCS", "HDFCBANK", "INFY", "ICICIBANK",
        "HINDUNILVR", "KOTAKBANK", "SBIN", "BHARTIARTL", "ITC",
        "AXISBANK", "LT", "BAJFINANCE", "WIPRO", "SUNPHARMA",
        "TITAN", "MARUTI", "ASIANPAINT", "TECHM", "HCLTECH",
        "NTPC", "POWERGRID", "COALINDIA", "ONGC", "BPCL",
        "DIVISLAB", "CIPLA", "EICHERMOT", "NESTLEIND", "ULTRACEMCO",
    ]
    # Fixed map, not a live yfinance lookup — predictable, free, no rate-limit
    # risk. yfinance's own sector labels are broad enough (e.g. every bank
    # plus BAJFINANCE all land under "Financial Services") that a live call
    # wouldn't actually be more precise for this watchlist. Falls back to
    # fundamental_service's live sector for anything not listed here (see
    # services/sector_service.py).
    SECTOR_MAP: dict = {
        "HDFCBANK": "FINANCIALS", "ICICIBANK": "FINANCIALS", "KOTAKBANK": "FINANCIALS",
        "SBIN": "FINANCIALS", "AXISBANK": "FINANCIALS", "BAJFINANCE": "FINANCIALS",
        "TCS": "IT", "INFY": "IT", "WIPRO": "IT", "TECHM": "IT", "HCLTECH": "IT",
        "RELIANCE": "OIL_GAS", "ONGC": "OIL_GAS", "BPCL": "OIL_GAS",
        "NTPC": "POWER", "POWERGRID": "POWER",
        "COALINDIA": "MINING",
        "HINDUNILVR": "FMCG", "ITC": "FMCG", "NESTLEIND": "FMCG",
        "SUNPHARMA": "PHARMA", "DIVISLAB": "PHARMA", "CIPLA": "PHARMA",
        "MARUTI": "AUTO", "EICHERMOT": "AUTO",
        "TITAN": "CONSUMER", "ASIANPAINT": "CONSUMER",
        "BHARTIARTL": "TELECOM",
        "LT": "CAPGOODS",
        "ULTRACEMCO": "CEMENT",
    }
    SCAN_INTERVAL_MINUTES: int = int(os.getenv("SCAN_INTERVAL_MINUTES", "15"))

    CORS_ORIGINS: list = [
        o.strip()
        for o in os.getenv("CORS_ORIGINS", "http://localhost:5173,http://localhost:3000").split(",")
        if o.strip()
    ]

    # ── Public base URL ───────────────────────────────────────────────────────
    # Used to build absolute links for the email/WhatsApp one-click approve/reject
    # buttons — those are opened from a mail or messaging app, so relative URLs
    # won't resolve.
    PUBLIC_APP_URL: str = os.getenv("PUBLIC_APP_URL", "https://jarvis.mytechexp.com")

    # ── In-memory session tokens ─────────────────────────────────────────────
    _kite_access_token: str = ""
    _fyers_access_token: str = ""

    @classmethod
    def set_access_token(cls, token: str):
        cls._kite_access_token = token

    @classmethod
    def get_access_token(cls) -> str:
        return cls._kite_access_token

    @classmethod
    def is_authenticated(cls) -> bool:
        return bool(cls._kite_access_token)

    @classmethod
    def clear_token(cls):
        cls._kite_access_token = ""

    @classmethod
    def set_fyers_token(cls, token: str):
        cls._fyers_access_token = token

    @classmethod
    def get_fyers_token(cls) -> str:
        return cls._fyers_access_token

    @classmethod
    def is_fyers_authenticated(cls) -> bool:
        return bool(cls._fyers_access_token)


settings = Settings()
