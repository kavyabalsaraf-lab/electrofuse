"""Security helpers for Electrofuse (password hashing, path safety, headers)."""

from pathlib import Path
import re
import secrets
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerifyMismatchError
from flask import Response

_ph = PasswordHasher(time_cost=2, memory_cost=65536, parallelism=2)

_SLUG_RE = re.compile(r"[^a-z0-9]+")


def hash_password(plain_password: str) -> str:
    """Hash a plaintext password using Argon2id."""
    return _ph.hash(plain_password)


def verify_password(password_hash: str, plain_password: str) -> bool:
    """Verify a plaintext password against an Argon2id hash."""
    try:
        return _ph.verify(password_hash, plain_password)
    except (VerifyMismatchError, InvalidHashError, TypeError):
        return False


def password_needs_rehash(password_hash: str) -> bool:
    """Check whether a stored hash should be upgraded."""
    try:
        return _ph.check_needs_rehash(password_hash)
    except (InvalidHashError, TypeError):
        return True


def safe_slug(value: str) -> str:
    """Generate a URL-safe lowercase slug."""
    cleaned = _SLUG_RE.sub("-", value.strip().lower()).strip("-")
    return cleaned or secrets.token_hex(4)


def resolve_safe_path(base_dir: Path, relative_path: str) -> Path:
    """Resolve a path inside base_dir and reject any path traversal attempts."""
    base = base_dir.resolve()
    candidate = (base / relative_path).resolve()
    try:
        candidate.relative_to(base)
    except ValueError as exc:
        raise ValueError("Unsafe file path detected.") from exc
    return candidate


def apply_security_headers(response: Response, is_production: bool = False) -> Response:
    """Attach hardened HTTP security headers to every response."""
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
    response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    response.headers.setdefault(
        "Permissions-Policy", "geolocation=(), microphone=(), camera=()"
    )
    response.headers.setdefault(
        "Content-Security-Policy",
        "default-src 'self'; "
        "script-src 'self'; "
        "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
        "font-src 'self' https://fonts.gstatic.com data:; "
        "img-src 'self' data: https:; "
        "frame-src https://www.youtube.com https://www.youtube-nocookie.com; "
        "media-src 'self'; "
        "connect-src 'self'; "
        "object-src 'none'; "
        "base-uri 'self'; "
        "frame-ancestors 'self';",
    )
    if is_production:
        response.headers.setdefault(
            "Strict-Transport-Security", "max-age=31536000; includeSubDomains"
        )
    return response

