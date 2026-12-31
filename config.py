"""Electrofuse application configuration."""

from datetime import timedelta
import os
from pathlib import Path
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")


def _as_bool(value: str | None, default: bool = False) -> bool:
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def _build_sqlite_uri(path: Path) -> str:
    # Convert Windows backslashes to forward slashes for SQLAlchemy SQLite URI
    return f"sqlite:///{path.resolve().as_posix()}"


def _resolve_database_uri() -> str:
    raw_url = (os.getenv("DATABASE_URL") or "").strip()
    if not raw_url:
        return _build_sqlite_uri(BASE_DIR / "instance" / "electrofuse.db")
    # Render / Heroku / Neon sometimes supply legacy postgres:// scheme
    if raw_url.startswith("postgres://"):
        raw_url = "postgresql://" + raw_url[len("postgres://") :]
    return raw_url


def _engine_options_for_uri(uri: str) -> dict:
    options: dict = {"pool_pre_ping": True}
    if uri.startswith("sqlite:"):
        options["connect_args"] = {"timeout": 30}
    return options


class BaseConfig:
    """Shared base configuration across all environments."""

    SECRET_KEY = os.getenv("SECRET_KEY", "dev-insecure-change-me-before-production")
    FERNET_KEY = os.getenv("FERNET_KEY", "")

    # Paths
    BASE_DIR = BASE_DIR
    INSTANCE_DIR = BASE_DIR / "instance"
    PRIVATE_STORAGE_DIR = Path(
        os.getenv("PRIVATE_STORAGE_DIR") or (BASE_DIR / "private_storage")
    ).resolve()
    PRIVATE_PROJECTS_DIR = PRIVATE_STORAGE_DIR / "projects"
    PRIVATE_PAYMENTS_DIR = PRIVATE_STORAGE_DIR / "payment_screenshots"
    PRIVATE_QR_DIR = PRIVATE_STORAGE_DIR / "qr"
    PUBLIC_UPLOADS_DIR = BASE_DIR / "app" / "static" / "uploads"

    # Database (SQLite locally; PostgreSQL on Render/Neon/Supabase via DATABASE_URL)
    SQLALCHEMY_DATABASE_URI = _resolve_database_uri()
    SQLALCHEMY_TRACK_MODIFICATIONS = False
    SQLALCHEMY_ENGINE_OPTIONS = _engine_options_for_uri(SQLALCHEMY_DATABASE_URI)

    # Site identity & configurable support contact
    SITE_NAME = os.getenv("SITE_NAME", "Electrofuse")
    SITE_TAGLINE = os.getenv("SITE_TAGLINE", "Build. Learn. Innovate.")
    SITE_DOMAIN = os.getenv("SITE_DOMAIN", "electrofuse.com")
    SUPPORT_EMAIL = os.getenv("SUPPORT_EMAIL", "")
    SUPPORT_WHATSAPP_NUMBER = os.getenv("SUPPORT_WHATSAPP_NUMBER", "")

    # Security & sessions
    WTF_CSRF_ENABLED = True
    WTF_CSRF_TIME_LIMIT = 3600
    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = "Lax"
    SESSION_COOKIE_SECURE = _as_bool(os.getenv("SESSION_COOKIE_SECURE"), False)
    REMEMBER_COOKIE_HTTPONLY = True
    REMEMBER_COOKIE_SAMESITE = "Lax"
    REMEMBER_COOKIE_SECURE = SESSION_COOKIE_SECURE
    PERMANENT_SESSION_LIFETIME = timedelta(
        hours=int(os.getenv("SESSION_LIFETIME_HOURS", "24"))
    )

    # Rate limiting (in-memory for single-worker SQLite dev/initial prod)
    RATELIMIT_STORAGE_URI = os.getenv("RATELIMIT_STORAGE_URI", "memory://")
    RATELIMIT_HEADERS_ENABLED = True

    # Upload limits in bytes
    MAX_SOURCE_CODE_BYTES = int(os.getenv("MAX_SOURCE_CODE_MB", "25")) * 1024 * 1024
    MAX_DOCUMENT_BYTES = int(os.getenv("MAX_DOCUMENT_MB", "50")) * 1024 * 1024
    MAX_IMAGE_BYTES = int(os.getenv("MAX_IMAGE_MB", "15")) * 1024 * 1024
    MAX_VIDEO_BYTES = int(os.getenv("MAX_VIDEO_MB", "500")) * 1024 * 1024
    MAX_ARCHIVE_BYTES = int(os.getenv("MAX_ARCHIVE_MB", "500")) * 1024 * 1024
    # Flask request ceiling (505 MB allows 500 MB file + multipart overhead)
    MAX_CONTENT_LENGTH = 505 * 1024 * 1024

    # Google OAuth (Phase 2)
    GOOGLE_CLIENT_ID = os.getenv("GOOGLE_CLIENT_ID", "")
    GOOGLE_CLIENT_SECRET = os.getenv("GOOGLE_CLIENT_SECRET", "")
    GOOGLE_REDIRECT_URI = os.getenv(
        "GOOGLE_REDIRECT_URI", "http://127.0.0.1:5000/auth/google/callback"
    )

    # Mail (Phase 2)
    MAIL_SERVER = os.getenv("MAIL_SERVER", "")
    MAIL_PORT = int(os.getenv("MAIL_PORT", "587"))
    MAIL_USE_TLS = _as_bool(os.getenv("MAIL_USE_TLS"), True)
    MAIL_USERNAME = os.getenv("MAIL_USERNAME", "")
    MAIL_PASSWORD = os.getenv("MAIL_PASSWORD", "")
    MAIL_DEFAULT_SENDER = os.getenv("MAIL_DEFAULT_SENDER", "")

    # Optional S3-compatible permanent object storage (Cloudflare R2 / B2 / Supabase S3 / AWS S3)
    # Leave blank locally to keep using private_storage/ on disk.
    S3_ENDPOINT_URL = os.getenv("S3_ENDPOINT_URL", "").strip()
    S3_BUCKET = os.getenv("S3_BUCKET", "").strip()
    S3_ACCESS_KEY_ID = os.getenv("S3_ACCESS_KEY_ID", "").strip()
    S3_SECRET_ACCESS_KEY = os.getenv("S3_SECRET_ACCESS_KEY", "").strip()
    S3_REGION = os.getenv("S3_REGION", "auto").strip() or "auto"


class DevelopmentConfig(BaseConfig):
    DEBUG = True
    TEMPLATES_AUTO_RELOAD = True


class TestingConfig(BaseConfig):
    TESTING = True
    WTF_CSRF_ENABLED = False
    SQLALCHEMY_DATABASE_URI = "sqlite:///:memory:"
    SECRET_KEY = "test-secret-key"
    RATELIMIT_ENABLED = False


class ProductionConfig(BaseConfig):
    DEBUG = False
    SESSION_COOKIE_SECURE = True
    REMEMBER_COOKIE_SECURE = True
    PREFERRED_URL_SCHEME = "https"

    @classmethod
    def validate(cls) -> None:
        secret = os.getenv("SECRET_KEY", "")
        if not secret or len(secret) < 32 or "change-this" in secret:
            raise RuntimeError(
                "Production requires a strong SECRET_KEY (>= 32 chars) in environment variables."
            )


CONFIG_MAP = {
    "development": DevelopmentConfig,
    "testing": TestingConfig,
    "production": ProductionConfig,
}

