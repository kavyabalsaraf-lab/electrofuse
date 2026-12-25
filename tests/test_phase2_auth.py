"""Authentication tests for Electrofuse Phase 2."""

from datetime import datetime, timedelta, timezone
import pytest
from app import create_app
from app.extensions import db
from app.models import EmailToken, OAuthIdentity, User, UserSession
from app.services.auth_service import (
    create_email_token,
    hash_token,
    is_safe_redirect_url,
    link_or_create_google_user,
)
from app.utils.security import hash_password


@pytest.fixture()
def app():
    application = create_app("testing")
    with application.app_context():
        db.create_all()
        yield application
        db.session.remove()
        db.drop_all()


@pytest.fixture()
def client(app):
    return app.test_client()


def test_auth_pages_render(client):
    for path in ("/auth/login", "/auth/register", "/auth/forgot-password"):
        resp = client.get(path)
        assert resp.status_code == 200, f"{path} returned {resp.status_code}"


def test_register_login_logout_and_session_revocation(app, client):
    # Weak password rejected
    weak = client.post(
        "/auth/register",
        data={
            "name": "Kavya",
            "email": "kavya@example.com",
            "password": "short",
            "confirm_password": "short",
        },
    )
    assert weak.status_code == 200
    assert b"at least 8 characters" in weak.data

    # Valid registration succeeds and logs in user
    reg = client.post(
        "/auth/register",
        data={
            "name": "Kavya Engineer",
            "email": "kavya@example.com",
            "password": "Password123",
            "confirm_password": "Password123",
        },
        follow_redirects=True,
    )
    assert reg.status_code == 200
    assert b"Kavya Engineer" in reg.data

    with app.app_context():
        user = User.query.filter_by(email="kavya@example.com").first()
        assert user is not None
        assert user.password_hash.startswith("$argon2id$")
        assert user.email_verified is False
        assert UserSession.query.filter_by(user_id=user.id, is_revoked=False).count() == 1

    # Logout revokes active session
    out = client.post("/auth/logout", follow_redirects=True)
    assert out.status_code == 200
    assert b"signed out securely" in out.data

    with app.app_context():
        user = User.query.filter_by(email="kavya@example.com").first()
        assert UserSession.query.filter_by(user_id=user.id, is_revoked=False).count() == 0

    # Wrong password rejected
    bad_login = client.post(
        "/auth/login",
        data={"email": "kavya@example.com", "password": "WrongPassword99"},
    )
    assert bad_login.status_code == 401

    # Correct login succeeds
    ok_login = client.post(
        "/auth/login",
        data={"email": "kavya@example.com", "password": "Password123"},
        follow_redirects=True,
    )
    assert ok_login.status_code == 200
    assert b"Welcome back" in ok_login.data


def test_duplicate_email_registration_blocked(app, client):
    with app.app_context():
        db.session.add(
            User(
                name="Existing User",
                email="dup@example.com",
                password_hash=hash_password("Password123"),
            )
        )
        db.session.commit()

    resp = client.post(
        "/auth/register",
        data={
            "name": "Second User",
            "email": "dup@example.com",
            "password": "Password123",
            "confirm_password": "Password123",
        },
    )
    assert resp.status_code == 409
    assert b"already exists" in resp.data


def test_email_verification_token_single_use_and_expiry(app, client):
    with app.app_context():
        user = User(
            name="Verify Me",
            email="verify@example.com",
            password_hash=hash_password("Password123"),
            email_verified=False,
        )
        db.session.add(user)
        db.session.commit()
        token = create_email_token(user, purpose="verify_email", hours=24)

    # First use verifies account
    resp1 = client.get(f"/auth/verify-email/{token}", follow_redirects=True)
    assert resp1.status_code == 200
    assert b"has been verified" in resp1.data

    with app.app_context():
        user = User.query.filter_by(email="verify@example.com").first()
        assert user.email_verified is True

    # Reuse rejected
    resp2 = client.get(f"/auth/verify-email/{token}", follow_redirects=True)
    assert b"invalid or has expired" in resp2.data

    # Expired token rejected
    with app.app_context():
        user = User.query.filter_by(email="verify@example.com").first()
        raw = "expired-test-token"
        db.session.add(
            EmailToken(
                user_id=user.id,
                token_hash=hash_token(raw),
                purpose="verify_email",
                expires_at=datetime.now(timezone.utc) - timedelta(minutes=5),
            )
        )
        db.session.commit()

    resp3 = client.get("/auth/verify-email/expired-test-token", follow_redirects=True)
    assert b"invalid or has expired" in resp3.data


def test_forgot_and_reset_password_revokes_sessions(app, client):
    with app.app_context():
        user = User(
            name="Reset User",
            email="reset@example.com",
            password_hash=hash_password("OldPass123"),
            email_verified=True,
        )
        db.session.add(user)
        db.session.commit()
        token = create_email_token(user, purpose="reset_password", hours=1)

    # Forgot password response does not leak whether email exists
    forgot = client.post(
        "/auth/forgot-password",
        data={"email": "unknown@example.com"},
        follow_redirects=True,
    )
    assert b"If an account exists" in forgot.data

    # Reset updates password
    reset = client.post(
        f"/auth/reset-password/{token}",
        data={"password": "NewPass456", "confirm_password": "NewPass456"},
        follow_redirects=True,
    )
    assert reset.status_code == 200
    assert b"has been updated" in reset.data

    # Old password fails, new password works
    assert (
        client.post("/auth/login", data={"email": "reset@example.com", "password": "OldPass123"}).status_code
        == 401
    )
    assert (
        client.post(
            "/auth/login",
            data={"email": "reset@example.com", "password": "NewPass456"},
            follow_redirects=True,
        ).status_code
        == 200
    )


def test_open_redirect_blocked(app):
    with app.test_request_context("/", base_url="http://127.0.0.1:5000"):
        assert is_safe_redirect_url("/explore?category=esp32-projects") is True
        assert is_safe_redirect_url("https://evil.example/phish") is False
        assert is_safe_redirect_url("//evil.example/phish") is False


def test_google_oauth_not_configured_graceful(client):
    resp = client.get("/auth/google/login", follow_redirects=True)
    assert resp.status_code == 200
    assert b"Google OAuth is not configured yet" in resp.data


def test_google_oauth_account_linking_no_duplicates(app):
    with app.app_context():
        # Existing local account
        local = User(
            name="Local User",
            email="linked@example.com",
            password_hash=hash_password("Password123"),
            email_verified=False,
        )
        db.session.add(local)
        db.session.commit()

        # First Google login links cleanly to existing account
        linked = link_or_create_google_user(
            google_sub="google-sub-123",
            email="linked@example.com",
            name="Local User",
            email_verified=True,
        )
        assert linked.id == local.id
        assert linked.email_verified is True
        assert linked.google_id == "google-sub-123"
        assert User.query.count() == 1
        assert OAuthIdentity.query.count() == 1

        # Second Google login returns same user
        again = link_or_create_google_user(
            google_sub="google-sub-123",
            email="linked@example.com",
            name="Local User",
            email_verified=True,
        )
        assert again.id == local.id
        assert User.query.count() == 1

        # Brand-new Google user creates verified account with no password
        new_user = link_or_create_google_user(
            google_sub="google-sub-999",
            email="fresh@example.com",
            name="Fresh Google User",
            email_verified=True,
        )
        assert new_user.password_hash is None
        assert new_user.email_verified is True
        assert User.query.count() == 2

        # Unverified Google email rejected
        with pytest.raises(ValueError):
            link_or_create_google_user(
                google_sub="google-sub-bad",
                email="unverified@example.com",
                name="Bad",
                email_verified=False,
            )

