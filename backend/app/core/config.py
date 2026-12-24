import os
from dotenv import load_dotenv

if os.getenv("ENV") != "docker":
    load_dotenv("dev.env")


class Settings:
    GEMINI_API_KEY: str = os.getenv("GEMINI_API_KEY", "")
    # News embeddings (search over stored news).
    OPENAI_API_KEY: str = os.getenv("OPENAI_API_KEY", "")
    GEMINI_MODEL: str = os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite")
    DATABASE_URL: str = os.getenv(
        "DB_URL",
        "postgresql+psycopg2://postgres:postgres@localhost:5432/stockolm",
    )
    NAVER_CLIENT_ID: str = os.getenv("NAVER_CLIENT_ID", "")
    NAVER_CLIENT_SECRET: str = os.getenv("NAVER_CLIENT_SECRET", "")
    DART_API_KEY: str = os.getenv("DART_API_KEY", "")
    DART_BASE_URL: str = os.getenv(
        "DART_BASE_URL",
        "https://opendart.fss.or.kr/api",
    )
    DART_TIMEOUT_SECONDS: float = float(os.getenv("DART_TIMEOUT_SECONDS", "10"))
    STOCK_CATALOG_CACHE_TTL_SECONDS: int = int(
        os.getenv("STOCK_CATALOG_CACHE_TTL_SECONDS", "86400")
    )

    # The SEC (US company reports) asks automated clients for a contact address.
    # Empty: no financials and no filing checks for US stocks.
    SEC_CONTACT_EMAIL: str = os.getenv("SEC_CONTACT_EMAIL", "")

    # Auth (single-user app). Generate JWT_SECRET with `openssl rand -hex 32`.
    JWT_SECRET: str = os.getenv("JWT_SECRET", "")
    JWT_EXPIRE_MINUTES: int = int(os.getenv("JWT_EXPIRE_MINUTES", str(60 * 24 * 7)))
    ADMIN_EMAIL: str = os.getenv("ADMIN_EMAIL", "")
    ADMIN_NAME: str = os.getenv("ADMIN_NAME", "admin")
    # bcrypt hash; create with `python -m app.scripts.hash_password`.
    ADMIN_PASSWORD_HASH: str = os.getenv("ADMIN_PASSWORD_HASH", "")
    # Optional TOTP (Google Authenticator etc.) secret for 2-step login.
    ADMIN_TOTP_SECRET: str = os.getenv("ADMIN_TOTP_SECRET", "")

    # Push notifications (Expo Push Service)
    EXPO_PUSH_URL: str = os.getenv(
        "EXPO_PUSH_URL", "https://exp.host/--/api/v2/push/send"
    )
    # Only needed when "enhanced push security" is on in the Expo project.
    EXPO_ACCESS_TOKEN: str = os.getenv("EXPO_ACCESS_TOKEN", "")

    # Worker
    MARKET_TIMEZONE: str = os.getenv("MARKET_TIMEZONE", "Asia/Seoul")
    # Daily-bar signals run after the KRX close (15:30 KST), Mon-Fri.
    SIGNAL_JOB_HOUR: int = int(os.getenv("SIGNAL_JOB_HOUR", "16"))
    SIGNAL_JOB_MINUTE: int = int(os.getenv("SIGNAL_JOB_MINUTE", "10"))

    # News judgment (stored articles + DART disclosures) of the watched stocks.
    NEWS_JOB_HOUR: int = int(os.getenv("NEWS_JOB_HOUR", "15"))
    NEWS_JOB_MINUTE: int = int(os.getenv("NEWS_JOB_MINUTE", "40"))
    # Financial (DART) check of the watched stocks, before the signal job.
    FINANCIAL_JOB_HOUR: int = int(os.getenv("FINANCIAL_JOB_HOUR", "15"))
    FINANCIAL_JOB_MINUTE: int = int(os.getenv("FINANCIAL_JOB_MINUTE", "50"))
    # Community mood check, once a day before the signal job.
    SENTIMENT_JOB_HOUR: int = int(os.getenv("SENTIMENT_JOB_HOUR", "15"))
    SENTIMENT_JOB_MINUTE: int = int(os.getenv("SENTIMENT_JOB_MINUTE", "55"))

    # Popular stocks are picked right after the close, before the opinions above,
    # so that these cover the new stocks too.
    POPULAR_JOB_HOUR: int = int(os.getenv("POPULAR_JOB_HOUR", "15"))
    POPULAR_JOB_MINUTE: int = int(os.getenv("POPULAR_JOB_MINUTE", "32"))

    # Chart check. After the close, so that today's price is in; just before the
    # signal job, so that its orders can show the opinion.
    TECHNICAL_JOB_HOUR: int = int(os.getenv("TECHNICAL_JOB_HOUR", "16"))
    TECHNICAL_JOB_MINUTE: int = int(os.getenv("TECHNICAL_JOB_MINUTE", "5"))

    # The hub reads the opinions and decides 매수/매도/유지. "false" goes back
    # to orders made directly from the technical signals.
    HUB_ENABLED: bool = os.getenv("HUB_ENABLED", "true").strip().lower() == "true"
    # A Gemini model, or an OpenAI one ("gpt-..."). Compare: app.scripts.try_hub.
    HUB_MODEL: str = os.getenv("HUB_MODEL", "") or GEMINI_MODEL
    HUB_MAX_BUYS_PER_DAY: int = int(os.getenv("HUB_MAX_BUYS_PER_DAY", "2"))

    # 한국투자증권 Open API (stage 2: paper account only). Only the worker
    # container gets these (backend/kis.env), so the API process cannot
    # reach the broker at all.
    KIS_ENV: str = os.getenv("KIS_ENV", "paper").strip().lower()
    KIS_APP_KEY: str = os.getenv("KIS_APP_KEY", "")
    KIS_APP_SECRET: str = os.getenv("KIS_APP_SECRET", "")
    # Account number as shown in the KIS app: "12345678-01" or "1234567801".
    KIS_ACCOUNT_NO: str = os.getenv("KIS_ACCOUNT_NO", "")
    KIS_PAPER_URL: str = os.getenv(
        "KIS_PAPER_URL", "https://openapivts.koreainvestment.com:29443"
    )
    # Optional: a live (실전투자) app key, used only to read the "조회 상위" ranking
    # when the paper key may not. It is never used for orders or accounts.
    KIS_RANKING_APP_KEY: str = os.getenv("KIS_RANKING_APP_KEY", "")
    KIS_RANKING_APP_SECRET: str = os.getenv("KIS_RANKING_APP_SECRET", "")
    KIS_LIVE_URL: str = os.getenv(
        "KIS_LIVE_URL", "https://openapi.koreainvestment.com:9443"
    )
    # The paper API refuses calls closer than about 1 second (EGW00201).
    KIS_MIN_INTERVAL_SECONDS: float = float(os.getenv("KIS_MIN_INTERVAL_SECONDS", "1.1"))

    # Defaults the risk manager uses while a limit is not set in the app.
    DEFAULT_MAX_ORDER_AMOUNT: float = float(os.getenv("DEFAULT_MAX_ORDER_AMOUNT", "1000000"))
    DEFAULT_MAX_POSITIONS: int = int(os.getenv("DEFAULT_MAX_POSITIONS", "5"))
    DEFAULT_MAX_WEIGHT_PER_SYMBOL: float = float(
        os.getenv("DEFAULT_MAX_WEIGHT_PER_SYMBOL", "0.2")
    )
    # Sell a holding once it closes this far below its buy price.
    DEFAULT_STOP_LOSS_RATE: float = float(os.getenv("DEFAULT_STOP_LOSS_RATE", "0.1"))

    # Read-only public status page (/status). Off unless set to "true".
    PUBLIC_STATUS_ENABLED: bool = os.getenv("PUBLIC_STATUS_ENABLED", "false").lower() == "true"
    # Signals appear on the public page only this many days after the signal date.
    PUBLIC_SIGNAL_DELAY_DAYS: int = int(os.getenv("PUBLIC_SIGNAL_DELAY_DAYS", "1"))

    # Comma-separated browser origins allowed to call the API (web dev only;
    # the native app does not need CORS).
    CORS_ORIGINS: list[str] = [
        origin.strip()
        for origin in os.getenv("CORS_ORIGINS", "").split(",")
        if origin.strip()
    ]


settings = Settings()
