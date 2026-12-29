"""Verify public customer login/registration routes are removed while security helpers remain intact."""

import pytest
from app import create_app
from app.extensions import db
from app.services.auth_service import is_safe_redirect_url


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


def test_public_login_and_registration_removed(client):
    for path in ("/auth/login", "/auth/register", "/auth/forgot-password", "/auth/google/login"):
        assert client.get(path).status_code == 404, f"{path} should be removed"

    home = client.get("/")
    assert home.status_code == 200
    assert b"/auth/login" not in home.data
    assert b"/auth/register" not in home.data
    assert b"My Orders" in home.data


def test_open_redirect_helper_still_safe(app):
    with app.test_request_context("/", base_url="http://127.0.0.1:5000"):
        assert is_safe_redirect_url("/explore?category=esp32-projects") is True
        assert is_safe_redirect_url("https://evil.example/phish") is False
        assert is_safe_redirect_url("//evil.example/phish") is False
