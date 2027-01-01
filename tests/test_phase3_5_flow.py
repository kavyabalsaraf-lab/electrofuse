"""End-to-end tests for no-login project click -> guest UPI checkout -> admin approval -> unlocked folder."""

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

        (application.config["PRIVATE_QR_DIR"] / "qr.png").write_bytes(_png_bytes())
        db.session.add(SiteSetting(setting_key="upi_qr_filename", setting_value="qr.png"))
        db.session.add(SiteSetting(setting_key="upi_qr_enabled", setting_value="1"))

        db.session.add(AdminUser(username="admin1", password_hash=hash_password("AdminPass!123"), is_active=True))
        db.session.commit()
        yield application
        db.session.remove()
        db.drop_all()


@pytest.fixture()
def client(app):
    return app.test_client()


def test_project_card_opens_checkout_directly_without_login(client):
    home = client.get("/")
    assert home.status_code == 200
    assert b"/projects/esp32-weather-node/checkout" in home.data

    # Goes straight to payment page — NO login redirect!
    checkout_page = client.get("/projects/esp32-weather-node/checkout")
    assert checkout_page.status_code == 200
    assert b"Scan &amp; Pay via UPI" in checkout_page.data or b"Scan & Pay via UPI" in checkout_page.data
    assert client.get("/projects/checkout/upi-qr").status_code == 200


def test_free_project_unlocks_immediately_without_login(client):
    page = client.get("/projects/arduino-led-blinker/checkout")
    assert page.status_code == 200
    assert b"Instant Free Access" in page.data

    claim = client.post("/projects/arduino-led-blinker/checkout", follow_redirects=True)
    assert claim.status_code == 200
    assert b"Full Folder Unlocked" in claim.data

    dash = client.get("/dashboard")
    assert dash.status_code == 200
    assert b"Arduino LED Blinker" in dash.data


def test_guest_paid_checkout_upi_screenshot_and_admin_unlock(app, client):
    with app.app_context():
        pub_f = ProjectFile.query.filter_by(original_filename="sample.png").first()
        lock_f = ProjectFile.query.filter_by(original_filename="secret.ino").first()
        pub_id, lock_id = pub_f.id, lock_f.id

    # Public preview works; locked file denied before approval
    assert client.get(f"/projects/esp32-weather-node/file/{pub_id}/stream").status_code == 200
    assert client.get(f"/projects/esp32-weather-node/file/{lock_id}/stream").status_code == 403

    # Invalid file rejected
    bad_up = client.post(
        "/projects/esp32-weather-node/checkout",
        data={
            "buyer_name": "Kavya Buyer",
            "buyer_email": "buyer@example.com",
            "payment_screenshot": (BytesIO(b"not an image"), "fake.exe"),
        },
        content_type="multipart/form-data",
    )
    assert bad_up.status_code == 400

    # Valid screenshot creates pending request & keeps folder locked
    ok_up = client.post(
        "/projects/esp32-weather-node/checkout",
        data={
            "buyer_name": "Kavya Buyer",
            "buyer_email": "buyer@example.com",
            "payment_screenshot": (BytesIO(_png_bytes()), "paid.png"),
        },
        content_type="multipart/form-data",
        follow_redirects=True,
    )
    assert ok_up.status_code == 200
    assert b"Pending Verification" in ok_up.data
    assert client.get(f"/projects/esp32-weather-node/file/{lock_id}/stream").status_code == 403

    # Admin manually approves -> unlocks folder for this guest browser!
    client.post("/admin/login", data={"username": "admin1", "password": "AdminPass!123"})
    with app.app_context():
        pr = PaymentRequest.query.first()
        pr_id = pr.id
        assert pr.screenshot_data is not None and len(pr.screenshot_data) > 0
        assert Purchase.query.first().status == "pending"
    shot_resp = client.get(f"/admin/payments/{pr_id}/screenshot")
    assert shot_resp.status_code == 200
    assert shot_resp.mimetype == "image/jpeg"
    assert client.post(f"/admin/payments/{pr_id}/review", data={"action": "approve"}).status_code == 302

    stream = client.get(f"/projects/esp32-weather-node/file/{lock_id}/stream")
    assert stream.status_code == 200
    assert b"paid" in stream.data

    dash = client.get("/dashboard")
    assert dash.status_code == 200
    assert b"ESP32 Weather Node" in dash.data
