"""Smoke and security baseline tests for Electrofuse Phase 1."""

from pathlib import Path
import pytest
from app import DEFAULT_CATEGORIES, create_app
from app.extensions import db
from app.models import Category, ContactMessage
from app.utils.security import hash_password, resolve_safe_path, safe_slug, verify_password


@pytest.fixture()
def app():
    application = create_app("testing")
    with application.app_context():
        db.create_all()
        for order, (name, description, icon_name) in enumerate(DEFAULT_CATEGORIES, start=1):
            db.session.add(
                Category(
                    name=name,
                    slug=safe_slug(name),
                    description=description,
                    icon_name=icon_name,
                    display_order=order,
                )
            )
        db.session.commit()
        yield application
        db.session.remove()
        db.drop_all()


@pytest.fixture()
def client(app):
    return app.test_client()


def test_public_pages_render(client):
    for path in ("/", "/explore", "/categories", "/about", "/contact", "/faq", "/privacy", "/terms"):
        resp = client.get(path)
        assert resp.status_code == 200, f"{path} returned {resp.status_code}"
    assert b"Discover." in client.get("/").data
    assert b"ESP32 Projects" in client.get("/").data


def test_health_and_security_headers(client):
    resp = client.get("/health")
    assert resp.status_code == 200
    assert resp.get_json() == {"status": "ok", "service": "electrofuse"}
    assert resp.headers.get("X-Content-Type-Options") == "nosniff"
    assert resp.headers.get("X-Frame-Options") == "SAMEORIGIN"
    assert "Content-Security-Policy" in resp.headers


def test_custom_404(client):
    resp = client.get("/non-existent-route")
    assert resp.status_code == 404
    assert b"Signal Lost" in resp.data


def test_contact_form_validation_and_persistence(app, client):
    bad = client.post(
        "/contact",
        data={"name": "A", "email": "not-an-email", "subject": "Hi", "message": "short"},
    )
    assert bad.status_code == 400

    good = client.post(
        "/contact",
        data={
            "name": "Kavya Engineer",
            "email": "kavya@example.com",
            "subject": "ESP32 Project Question",
            "message": "Is the full schematic included inside the project folder?",
        },
        follow_redirects=True,
    )
    assert good.status_code == 200
    with app.app_context():
        assert ContactMessage.query.count() == 1


def test_argon2_password_hashing():
    hashed = hash_password("Str0ng!ElectrofusePass")
    assert hashed.startswith("$argon2id$")
    assert verify_password(hashed, "Str0ng!ElectrofusePass") is True
    assert verify_password(hashed, "wrong-password") is False


def test_path_traversal_protection(tmp_path: Path):
    safe = resolve_safe_path(tmp_path, "projects/esp32/code.ino")
    assert safe.is_relative_to(tmp_path.resolve())
    with pytest.raises(ValueError):
        resolve_safe_path(tmp_path, "../../etc/passwd")

