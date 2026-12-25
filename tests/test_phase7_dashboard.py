"""Tests for Electrofuse Phase 7 User Dashboard (profile, password, sessions) & dynamic support settings."""

import pytest
from app import create_app
from app.extensions import db
from app.models import User, UserSession
from app.services.audit_service import set_setting
from app.utils.security import hash_password


@pytest.fixture()
def app():
    application = create_app("testing")
    with application.app_context():
        db.create_all()
        db.session.add(
            User(
                name="Kavya Old",
                email="kavya@example.com",
                password_hash=hash_password("OldPass123"),
                email_verified=True,
            )
        )
        db.session.commit()
        yield application
        db.session.remove()
        db.drop_all()


@pytest.fixture()
def client(app):
    return app.test_client()


def test_dashboard_requires_login(client):
    resp = client.get("/dashboard")
    assert resp.status_code == 302
    assert "/auth/login" in resp.headers["Location"]


def test_profile_update_password_change_and_sessions(app, client):
    client.post("/auth/login", data={"email": "kavya@example.com", "password": "OldPass123"})

    # Add a simulated second active session on another device
    with app.app_context():
        user = User.query.filter_by(email="kavya@example.com").first()
        other = UserSession(
            user_id=user.id,
            session_token_hash="other-device-hash",
            ip_address="10.0.0.5",
            user_agent="Other Browser",
        )
        db.session.add(other)
        db.session.commit()
        other_id = other.id

    # Update name
    upd = client.post("/dashboard/profile", data={"name": "Kavya New"}, follow_redirects=True)
    assert upd.status_code == 200
    assert b"Kavya New" in upd.data

    # Wrong current password rejected
    bad_pw = client.post(
        "/dashboard/password",
        data={
            "current_password": "WrongPassword99",
            "new_password": "NewPass456",
            "confirm_password": "NewPass456",
        },
        follow_redirects=True,
    )
    assert b"Current password is incorrect" in bad_pw.data

    # Valid password change succeeds and revokes the OTHER session while keeping current
    ok_pw = client.post(
        "/dashboard/password",
        data={
            "current_password": "OldPass123",
            "new_password": "NewPass456",
            "confirm_password": "NewPass456",
        },
        follow_redirects=True,
    )
    assert b"Password updated" in ok_pw.data
    with app.app_context():
        assert db.session.get(UserSession, other_id).is_revoked is True

    # Confirm new password works on login
    client.post("/auth/logout")
    assert client.post("/auth/login", data={"email": "kavya@example.com", "password": "OldPass123"}).status_code == 401
    assert client.post("/auth/login", data={"email": "kavya@example.com", "password": "NewPass456"}).status_code == 302


def test_dynamic_support_contact_settings(app, client):
    with app.app_context():
        set_setting("support_email_override", "helpdesk@electrofuse.example")
        set_setting("support_whatsapp_override", "+910000000000")

    resp = client.get("/contact")
    assert resp.status_code == 200
    assert b"helpdesk@electrofuse.example" in resp.data
    assert b"+910000000000" in resp.data
