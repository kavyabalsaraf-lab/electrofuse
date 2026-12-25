"""End-to-end tests for project click -> checkout -> UPI payment -> admin approval -> unlocked folder."""

from io import BytesIO
from pathlib import Path
from PIL import Image
import pytest
from app import DEFAULT_CATEGORIES, create_app
from app.extensions import db
from app.models import (
    AdminUser,
    Category,
    PaymentRequest,
    Project,
    ProjectFile,
    ProjectFolder,
    Purchase,
    SiteSetting,
    User,
)
from app.utils.security import hash_password, safe_slug


def _png_bytes() -> bytes:
    buf = BytesIO()
    Image.new("RGB", (80, 80), color=(139, 92, 246)).save(buf, format="PNG")
    return buf.getvalue()


@pytest.fixture()
def app(tmp_path: Path):
    application = create_app("testing")
    application.config.update(
        PRIVATE_STORAGE_DIR=tmp_path / "private_storage",
        PRIVATE_PROJECTS_DIR=tmp_path / "private_storage" / "projects",
        PRIVATE_PAYMENTS_DIR=tmp_path / "private_storage" / "payment_screenshots",
        PRIVATE_QR_DIR=tmp_path / "private_storage" / "qr",
        PUBLIC_UPLOADS_DIR=tmp_path / "public_uploads",
    )
    for key in ("PRIVATE_PROJECTS_DIR", "PRIVATE_PAYMENTS_DIR", "PRIVATE_QR_DIR", "PUBLIC_UPLOADS_DIR"):
        Path(application.config[key]).mkdir(parents=True, exist_ok=True)

    with application.app_context():
        db.create_all()
        for order, (name, desc, icon) in enumerate(DEFAULT_CATEGORIES, start=1):
            db.session.add(
                Category(name=name, slug=safe_slug(name), description=desc, icon_name=icon, display_order=order)
            )
        db.session.commit()

        cat = Category.query.filter_by(slug="esp32-projects").first()
        paid_proj = Project(
            title="ESP32 Weather Node",
            slug="esp32-weather-node",
            short_description="Live temperature & humidity station.",
            category_id=cat.id,
            price=149,
            is_published=True,
            is_featured=True,
        )
        free_proj = Project(
            title="Arduino LED Blinker",
            slug="arduino-led-blinker",
            short_description="Beginner free starter kit.",
            category_id=cat.id,
            price=0,
            is_published=True,
        )
        db.session.add_all([paid_proj, free_proj])
        db.session.flush()

        pub_folder = ProjectFolder(project_id=paid_proj.id, folder_name="Sample Images", is_preview=True)
        lock_folder = ProjectFolder(project_id=paid_proj.id, folder_name="Source Code", is_preview=False)
        db.session.add_all([pub_folder, lock_folder])
        db.session.flush()

        # Write real files on disk inside tmp private_storage
        pdir = application.config["PRIVATE_PROJECTS_DIR"] / "esp32-projects" / str(paid_proj.id)
        pdir.mkdir(parents=True, exist_ok=True)
        (pdir / "sample.png").write_bytes(_png_bytes())
        (pdir / "secret.ino").write_bytes(b"void setup() { /* paid */ }\n")

        db.session.add(
            ProjectFile(
                project_id=paid_proj.id,
                folder_id=pub_folder.id,
                original_filename="sample.png",
                storage_filename="sample.png",
                storage_path=f"esp32-projects/{paid_proj.id}/sample.png",
                file_extension="png",
                mime_type="image/png",
                file_size=len(_png_bytes()),
                is_preview=True,
            )
        )
        db.session.add(
            ProjectFile(
                project_id=paid_proj.id,
                folder_id=lock_folder.id,
                original_filename="secret.ino",
                storage_filename="secret.ino",
                storage_path=f"esp32-projects/{paid_proj.id}/secret.ino",
                file_extension="ino",
                mime_type="text/plain",
                file_size=28,
                is_preview=False,
            )
        )

        # Static UPI QR saved in private storage
        (application.config["PRIVATE_QR_DIR"] / "qr.png").write_bytes(_png_bytes())
        db.session.add(SiteSetting(setting_key="upi_qr_filename", setting_value="qr.png"))
        db.session.add(SiteSetting(setting_key="upi_qr_enabled", setting_value="1"))

        db.session.add(User(name="Buyer", email="buyer@example.com", password_hash=hash_password("BuyerPass123"), email_verified=True))
        db.session.add(AdminUser(username="admin1", password_hash=hash_password("AdminPass!123"), is_active=True))
        db.session.commit()
        yield application
        db.session.remove()
        db.drop_all()


@pytest.fixture()
def client(app):
    return app.test_client()


def test_project_card_links_directly_to_checkout(client):
    home = client.get("/")
    assert home.status_code == 200
    assert b"/projects/esp32-weather-node/checkout" in home.data

    # Clicking checkout while logged out redirects to login with ?next= checkout URL
    go = client.get("/projects/esp32-weather-node/checkout")
    assert go.status_code == 302
    assert "/auth/login" in go.headers["Location"]
    assert "esp32-weather-node" in go.headers["Location"]


def test_free_project_unlocks_immediately(app, client):
    client.post("/auth/login", data={"email": "buyer@example.com", "password": "BuyerPass123"})
    page = client.get("/projects/arduino-led-blinker/checkout")
    assert page.status_code == 200
    assert b"Instant Free Access" in page.data

    claim = client.post("/projects/arduino-led-blinker/checkout", follow_redirects=True)
    assert claim.status_code == 200
    assert b"Full Folder Unlocked" in claim.data

    with app.app_context():
        pu = Purchase.query.filter_by(status="approved").first()
        assert pu is not None and pu.amount == 0


def test_paid_checkout_upi_screenshot_and_access_control(app, client):
    with app.app_context():
        pub_f = ProjectFile.query.filter_by(original_filename="sample.png").first()
        lock_f = ProjectFile.query.filter_by(original_filename="secret.ino").first()
        pub_id, lock_id = pub_f.id, lock_f.id

    # Public preview works without login; locked file denied
    assert client.get(f"/projects/esp32-weather-node/file/{pub_id}/stream").status_code == 200
    assert client.get(f"/projects/esp32-weather-node/file/{lock_id}/stream").status_code == 403

    # Log in via ?next= checkout redirect
    client.post(
        "/auth/login?next=/projects/esp32-weather-node/checkout",
        data={"email": "buyer@example.com", "password": "BuyerPass123"},
    )
    checkout_page = client.get("/projects/esp32-weather-node/checkout")
    assert checkout_page.status_code == 200
    assert b"Scan &amp; Pay via UPI" in checkout_page.data or b"Scan & Pay via UPI" in checkout_page.data
    assert client.get("/projects/checkout/upi-qr").status_code == 200

    # Invalid file rejected
    bad_up = client.post(
        "/projects/esp32-weather-node/checkout",
        data={"payment_screenshot": (BytesIO(b"not an image"), "fake.exe")},
        content_type="multipart/form-data",
    )
    assert bad_up.status_code == 400

    # Valid screenshot creates pending request & DOES NOT unlock file yet
    ok_up = client.post(
        "/projects/esp32-weather-node/checkout",
        data={"payment_screenshot": (BytesIO(_png_bytes()), "paid.png")},
        content_type="multipart/form-data",
        follow_redirects=True,
    )
    assert ok_up.status_code == 200
    assert b"Pending Verification" in ok_up.data
    assert client.get(f"/projects/esp32-weather-node/file/{lock_id}/stream").status_code == 403

    # Admin manually approves -> unlocks folder & protected file!
    client.post("/admin/login", data={"username": "admin1", "password": "AdminPass!123"})
    with app.app_context():
        pr_id = PaymentRequest.query.first().id
    assert client.post(f"/admin/payments/{pr_id}/review", data={"action": "approve"}).status_code == 302

    # Buyer can now stream the protected code file & see it in /dashboard
    stream = client.get(f"/projects/esp32-weather-node/file/{lock_id}/stream")
    assert stream.status_code == 200
    assert b"paid" in stream.data
    dash = client.get("/dashboard")
    assert dash.status_code == 200
    assert b"ESP32 Weather Node" in dash.data
