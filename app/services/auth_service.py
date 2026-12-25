"""Authentication service helpers: tokens, sessions, safe redirects, OAuth linking."""

from datetime import datetime, timedelta, timezone
import hashlib
import secrets
from urllib.parse import urljoin, urlparse
from flask import current_app, request, session, url_for
from app.extensions import db
from app.models import EmailToken, OAuthIdentity, User, UserSession
from app.services.email_service import send_email


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _ensure_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def hash_token(raw_token: str) -> str:
    """Hash opaque random tokens with SHA-256 before storing in the database."""
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def is_safe_redirect_url(target: str | None) -> bool:
    """Prevent open-redirect attacks by allowing only same-host HTTP(S) relative URLs."""
    if not target:
        return False
    ref_url = urlparse(request.host_url)
    test_url = urlparse(urljoin(request.host_url, target))
    return (
        test_url.scheme in ("http", "https")
        and ref_url.netloc == test_url.netloc
        and not target.startswith("//")
    )


def create_email_token(user: User, purpose: str, hours: int = 24) -> str:
    """Invalidate previous unused tokens of the same purpose and issue a fresh one."""
    now = utcnow()
    EmailToken.query.filter_by(user_id=user.id, purpose=purpose, used_at=None).update(
        {"used_at": now}
    )
    raw_token = secrets.token_urlsafe(32)
    entry = EmailToken(
        user_id=user.id,
        token_hash=hash_token(raw_token),
        purpose=purpose,
        expires_at=now + timedelta(hours=hours),
    )
    db.session.add(entry)
    db.session.commit()
    return raw_token


def consume_email_token(raw_token: str, purpose: str) -> User | None:
    """Validate and single-use consume a token; return its User or None."""
    if not raw_token or len(raw_token) > 200:
        return None
    token_row = EmailToken.query.filter_by(
        token_hash=hash_token(raw_token), purpose=purpose
    ).first()
    if not token_row or token_row.used_at is not None:
        return None
    if _ensure_utc(token_row.expires_at) < utcnow():
        return None
    token_row.used_at = utcnow()
    db.session.commit()
    return token_row.user


def send_verification_email(user: User) -> str:
    raw_token = create_email_token(user, purpose="verify_email", hours=24)
    verify_url = url_for("auth.verify_email", token=raw_token, _external=True)
    body = (
        f"Hello {user.name},\n\n"
        f"Welcome to Electrofuse! Please verify your email address by opening the link below:\n\n"
        f"{verify_url}\n\n"
        f"This link expires in 24 hours. If you did not create an account, you can ignore this email.\n"
    )
    send_email(user.email, "Verify your Electrofuse email address", body)
    return verify_url


def send_password_reset_email(user: User) -> str:
    raw_token = create_email_token(user, purpose="reset_password", hours=1)
    reset_url = url_for("auth.reset_password", token=raw_token, _external=True)
    body = (
        f"Hello {user.name},\n\n"
        f"We received a request to reset your Electrofuse password. Use the link below to set a new password:\n\n"
        f"{reset_url}\n\n"
        f"This link expires in 1 hour. If you did not request a reset, you can safely ignore this email.\n"
    )
    send_email(user.email, "Reset your Electrofuse password", body)
    return reset_url


def start_user_session(user: User) -> UserSession:
    """Create a revocable server-side session record bound to the Flask session."""
    raw_session_token = secrets.token_urlsafe(32)
    ip_addr = (request.remote_addr or "")[:64]
    ua = (request.headers.get("User-Agent") or "")[:255]
    record = UserSession(
        user_id=user.id,
        session_token_hash=hash_token(raw_session_token),
        ip_address=ip_addr,
        user_agent=ua,
    )
    db.session.add(record)
    db.session.commit()
    session["ef_session_token"] = raw_session_token
    session.permanent = True
    return record


def revoke_current_session() -> None:
    """Mark the active user session record as revoked."""
    raw_token = session.pop("ef_session_token", None)
    if not raw_token:
        return
    record = UserSession.query.filter_by(
        session_token_hash=hash_token(raw_token), is_revoked=False
    ).first()
    if record:
        record.is_revoked = True
        record.last_seen_at = utcnow()
        db.session.commit()


def is_current_session_valid(user: User) -> bool:
    """Check whether the browser's session token is active and not revoked."""
    raw_token = session.get("ef_session_token")
    if not raw_token:
        return False
    record = UserSession.query.filter_by(
        user_id=user.id, session_token_hash=hash_token(raw_token), is_revoked=False
    ).first()
    if not record:
        return False
    return True


def link_or_create_google_user(google_sub: str, email: str, name: str, email_verified: bool) -> User:
    """Safely sign in, link an existing email account, or register a new Google user."""
    normalized_email = email.strip().lower()
    display_name = (name or normalized_email.split("@")[0]).strip()[:120]

    # 1. Existing OAuth identity match
    identity = OAuthIdentity.query.filter_by(
        provider="google", provider_user_id=google_sub
    ).first()
    if identity:
        user = identity.user
        if email_verified and not user.email_verified:
            user.email_verified = True
            db.session.commit()
        return user

    # 2. Existing user matching google_id
    user = User.query.filter_by(google_id=google_sub).first()
    if user:
        db.session.add(
            OAuthIdentity(
                user_id=user.id,
                provider="google",
                provider_user_id=google_sub,
                email=normalized_email,
            )
        )
        db.session.commit()
        return user

    # 3. Existing local account with the same verified email -> link safely (no duplicates)
    user = User.query.filter_by(email=normalized_email).first()
    if user:
        if not email_verified:
            raise ValueError(
                "Your Google email is not verified. Please verify it before linking."
            )
        if user.google_id and user.google_id != google_sub:
            raise ValueError(
                "This email is already linked to a different Google account."
            )
        user.google_id = google_sub
        user.email_verified = True
        db.session.add(
            OAuthIdentity(
                user_id=user.id,
                provider="google",
                provider_user_id=google_sub,
                email=normalized_email,
            )
        )
        db.session.commit()
        return user

    # 4. Brand-new user via Google
    if not email_verified:
        raise ValueError("Google returned an unverified email address.")

    user = User(
        name=display_name,
        email=normalized_email,
        password_hash=None,
        google_id=google_sub,
        email_verified=True,
        is_active=True,
    )
    db.session.add(user)
    db.session.flush()
    db.session.add(
        OAuthIdentity(
            user_id=user.id,
            provider="google",
            provider_user_id=google_sub,
            email=normalized_email,
        )
    )
    db.session.commit()
    return user


def is_google_oauth_configured() -> bool:
    return bool(
        current_app.config.get("GOOGLE_CLIENT_ID", "").strip()
        and current_app.config.get("GOOGLE_CLIENT_SECRET", "").strip()
    )

