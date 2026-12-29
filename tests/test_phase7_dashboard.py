"""Tests for no-login My Orders page and dynamic admin support contact settings."""

import pytest
from app import create_app
from app.extensions import db
from app.services.audit_service import set_setting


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


def test_orders_page_accessible_without_login(client):
    resp = client.get("/dashboard")
    assert resp.status_code == 200
    assert b"Unlocked Projects" in resp.data
    assert b"No login required" in resp.data


def test_dynamic_support_contact_settings(app, client):
    with app.app_context():
        set_setting("support_email_override", "helpdesk@electrofuse.example")
        set_setting("support_whatsapp_override", "+910000000000")

    resp = client.get("/contact")
    assert resp.status_code == 200
    assert b"helpdesk@electrofuse.example" in resp.data
    assert b"+910000000000" in resp.data
