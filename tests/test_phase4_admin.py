"""Comprehensive tests for Electrofuse Admin Portal & Visual File Manager."""

from io import BytesIO
from pathlib import Path
from cryptography.fernet import Fernet
from PIL import Image
import pyotp
import pytest
from app import DEFAULT_CATEGORIES, create_app
from app.extensions import db
from app.models import (
    AdminUser,
    AuditLog,
    Category,
    PaymentRequest,
    Project,
    ProjectFile,
    ProjectFolder,
    Purchase,
    User,
)
from app.utils.security import hash_password, safe_slug


def _png_bytes() -> bytes:
    buf = BytesIO()
    img = Image.new("RGB", (64, 64), color=(22, 139, 255))
    img.save(buf, format="PNG")
    return buf.getvalue()


@pytest.fixture()
def app(tmp_path: Path):
    application = create_app("testing")
    application.config.update(
        FERNET_KEY=Fernet.generate_key().decode(),
        PRIVATE_STORAGE_DIR=tmp_path / "private_storage",
        PRIVATE_PROJECTS_DIR=tmp_path / "private_storage" / "projects",
        PRIVATE_PAYMENTS_DIR=tmp_path / "private_storage" / "payment_screenshots",
        PRIVATE_QR_DIR=tmp_path / "private_storage" / "qr",
        PUBLIC_UPLOADS_DIR=tmp_path / "public_uploads",
    )
    for key in (
        "PRIVATE_PROJECTS_DIR",
        "PRIVATE_PAYMENTS_DIR",
        "PRIVATE_QR_DIR",
        "PUBLIC_UPLOADS_DIR",
    ):
        Path(application.config[key]).mkdir(parents=True, exist_ok=True)

    with application.app_context():
        db.create_all()
        for order, (name, desc, icon) in enumerate(DEFAULT_CATEGORIES, start=1):
            db.session.add(
                Category(
                    name=name,
                    slug=safe_slug(name),
                    description=desc,
                    icon_name=icon,
                    display_order=order,
                )
            )
        admin = AdminUser(
            username="rootadmin",
            password_hash=hash_password("SuperAdmin!123"),
            is_active=True,
        )
        db.session.add(admin)
        db.session.commit()
        yield application
        db.session.remove()
        db.drop_all()


@pytest.fixture()
def client(app):
    return app.test_client()


def _login_admin(client):
    return client.post(
        "/admin/login",
        data={"username": "rootadmin", "password": "SuperAdmin!123"},
        follow_redirects=True,
    )


def test_admin_requires_separate_auth(app, client):
    # Anonymous redirected to /admin/login
    resp = client.get("/admin/dashboard")
    assert resp.status_code == 302
    assert "/admin/login" in resp.headers["Location"]

    # Admin portal remains protected even after a guest unlocks a free project
    with client.session_transaction() as sess:
        sess["ef_unlocked_projects"] = [1]
    resp2 = client.get("/admin/dashboard")
    assert resp2.status_code == 302
    assert "/admin/login" in resp2.headers["Location"]


def test_admin_lockout_after_repeated_failures(client):
    for _ in range(5):
        r = client.post("/admin/login", data={"username": "rootadmin", "password": "wrong"})
        assert r.status_code == 401
    locked = client.post("/admin/login", data={"username": "rootadmin", "password": "SuperAdmin!123"})
    assert locked.status_code == 423


def test_admin_2fa_enrollment_and_login_flow(app, client):
    _login_admin(client)
    start = client.post("/admin/security/2fa", data={"action": "start_enroll"})
    assert start.status_code == 200
    with client.session_transaction() as sess:
        secret = sess["ef_admin_enroll_secret"]

    code = pyotp.TOTP(secret).now()
    confirm = client.post("/admin/security/2fa", data={"action": "confirm_enroll", "code": code})
    assert confirm.status_code == 200
    assert b"Save Your Backup Recovery Codes" in confirm.data

    # Log out and sign back in -> must pass 2FA challenge
    client.post("/admin/logout")
    step1 = client.post(
        "/admin/login",
        data={"username": "rootadmin", "password": "SuperAdmin!123"},
    )
    assert step1.status_code == 302
    assert "/admin/verify-2fa" in step1.headers["Location"]

    # Wrong code denied
    bad = client.post("/admin/verify-2fa", data={"code": "000000"})
    assert bad.status_code == 401

    # Valid TOTP succeeds
    good = client.post("/admin/verify-2fa", data={"code": pyotp.TOTP(secret).now()}, follow_redirects=True)
    assert good.status_code == 200
    assert b"Dashboard Overview" in good.data


def test_project_crud_file_manager_upload_preview_and_stream(app, client):
    _login_admin(client)
    with app.app_context():
        cat = Category.query.filter_by(slug="esp32-projects").first()
        cat_id = cat.id

    # Create project with default folders
    resp = client.post(
        "/admin/projects/new",
        data={
            "title": "ESP32 Smart Energy Meter",
            "category_id": cat_id,
            "price": "199.00",
            "short_description": "Monitor AC voltage and current over Wi-Fi.",
            "is_published": "on",
            "create_default_folders": "on",
            "thumbnail": (BytesIO(_png_bytes()), "thumb.png"),
        },
        content_type="multipart/form-data",
        follow_redirects=True,
    )
    assert resp.status_code == 200
    assert b"ESP32 Smart Energy Meter" in resp.data

    with app.app_context():
        project = Project.query.first()
        assert project is not None
        assert project.price == 199
        assert ProjectFolder.query.filter_by(project_id=project.id).count() == 6
        code_folder = ProjectFolder.query.filter_by(project_id=project.id, folder_name="Source Code").first()
        pid, code_fid = project.id, code_folder.id

    # Upload valid Arduino code via AJAX
    up_code = client.post(
        f"/admin/files/{pid}/upload",
        data={
            "folder_id": code_fid,
            "files": (BytesIO(b"void setup() {}\nvoid loop() {}\n"), "meter.ino"),
        },
        headers={"X-Requested-With": "XMLHttpRequest", "Accept": "application/json"},
        content_type="multipart/form-data",
    )
    assert up_code.status_code == 200
    assert up_code.get_json()["ok"] is True

    # Upload valid ZIP simulation archive header
    up_zip = client.post(
        f"/admin/files/{pid}/upload",
        data={
            "folder_id": code_fid,
            "files": (BytesIO(b"PK\x03\x04dummyzipdata12345"), "sim_project.zip"),
        },
        headers={"X-Requested-With": "XMLHttpRequest", "Accept": "application/json"},
        content_type="multipart/form-data",
    )
    assert up_zip.status_code == 200

    # Reject disallowed extension (.exe)
    bad_ext = client.post(
        f"/admin/files/{pid}/upload",
        data={
            "folder_id": code_fid,
            "files": (BytesIO(b"MZfake"), "virus.exe"),
        },
        headers={"X-Requested-With": "XMLHttpRequest", "Accept": "application/json"},
        content_type="multipart/form-data",
    )
    assert bad_ext.status_code == 400
    assert bad_ext.get_json()["ok"] is False

    # Reject spoofed MP4 signature
    bad_mp4 = client.post(
        f"/admin/files/{pid}/upload",
        data={
            "files": (BytesIO(b"NOT_A_REAL_MP4_FILE"), "demo.mp4"),
        },
        headers={"X-Requested-With": "XMLHttpRequest", "Accept": "application/json"},
        content_type="multipart/form-data",
    )
    assert bad_mp4.status_code == 400

    # Code preview + HTTP 206 Range stream on uploaded file
    with app.app_context():
        ino_file = ProjectFile.query.filter_by(original_filename="meter.ino").first()
        assert ino_file is not None
        fid = ino_file.id

    preview = client.get(f"/admin/files/{pid}/item/{fid}/preview")
    assert preview.status_code == 200
    assert b"codehilite" in preview.data

    rng = client.get(f"/admin/files/{pid}/item/{fid}/stream", headers={"Range": "bytes=0-10"})
    assert rng.status_code == 206
    assert rng.headers.get("Content-Range", "").startswith("bytes 0-10/")
    assert rng.data == b"void setup("

    # Pricing validation rejects negative price
    neg = client.post("/admin/pricing", data={"project_id": pid, "price": "-10"}, follow_redirects=True)
    assert b"non-negative" in neg.data

    # Valid price update works (₹0 free)
    free_ok = client.post("/admin/pricing", data={"project_id": pid, "price": "0"}, follow_redirects=True)
    assert free_ok.status_code == 200
    with app.app_context():
        assert db.session.get(Project, pid).price == 0


def test_qr_upload_and_payment_review_atomic(app, client):
    _login_admin(client)

    # Upload static UPI QR image
    qr_up = client.post(
        "/admin/qr-settings",
        data={"action": "upload", "qr_image": (BytesIO(_png_bytes()), "upi.png")},
        content_type="multipart/form-data",
        follow_redirects=True,
    )
    assert qr_up.status_code == 200
    assert client.get("/admin/qr-settings/preview").status_code == 200

    # Create dummy pending purchase + payment request and approve atomically
    with app.app_context():
        cat = Category.query.first()
        user = User(name="Buyer", email="buyer@example.com", password_hash=hash_password("BuyerPass123"))
        proj = Project(title="Paid Bot", slug="paid-bot", category_id=cat.id, price=149, is_published=True)
        db.session.add_all([user, proj])
        db.session.flush()
        purchase = Purchase(user_id=user.id, project_id=proj.id, amount=149, status="pending")
        db.session.add(purchase)
        db.session.flush()
        pr = PaymentRequest(
            purchase_id=purchase.id,
            user_id=user.id,
            project_id=proj.id,
            amount=149,
            screenshot_path="proof.png",
            status="pending",
        )
        db.session.add(pr)
        db.session.commit()
        pr_id, pu_id = pr.id, purchase.id

    approve = client.post(f"/admin/payments/{pr_id}/review", data={"action": "approve"}, follow_redirects=True)
    assert approve.status_code == 200
    assert b"unlocked for the user" in approve.data

    # Idempotent: cannot approve twice
    twice = client.post(f"/admin/payments/{pr_id}/review", data={"action": "reject"}, follow_redirects=True)
    assert b"already been processed" in twice.data

    with app.app_context():
        assert db.session.get(Purchase, pu_id).status == "approved"
        assert AuditLog.query.filter_by(action="payment_approved").count() == 1


    # Verify QR ID generates a real scannable PNG and removes HTTP URL box
    qr_page = client.get("/admin/qr-settings")
    assert b"upiQrUrl" not in qr_page.data
    assert b"upiId" in qr_page.data

    bad_upi = client.post("/admin/qr-settings", data={"action": "save_upi_details", "upi_id": "invalid-upi"}, follow_redirects=True)
    assert b"valid UPI ID" in bad_upi.data

    ok_upi = client.post("/admin/qr-settings", data={"action": "save_upi_details", "upi_id": "electrofuse@okaxis"}, follow_redirects=True)
    assert ok_upi.status_code == 200
    assert b"generated automatically" in ok_upi.data

    gen_qr = client.get("/admin/qr-settings/preview")
    assert gen_qr.status_code == 200
    assert gen_qr.mimetype == "image/png"
    assert gen_qr.data.startswith(b"\x89PNG")

    checkout_qr = client.get("/projects/checkout/upi-qr?project=paid-bot")
    assert checkout_qr.status_code == 200
    assert checkout_qr.mimetype == "image/png"
    assert checkout_qr.data.startswith(b"\x89PNG")

    checkout_html = client.get("/projects/paid-bot/checkout")
    assert checkout_html.status_code == 200
    assert b"electrofuse@okaxis" not in checkout_html.data

    # Payments reset requires typing RESET and keeps projects & QR intact
    bad_reset = client.post("/admin/payments/reset", data={"confirm_text": "nope"}, follow_redirects=True)
    assert b"Reset canceled" in bad_reset.data
    with app.app_context():
        assert PaymentRequest.query.count() == 1

    ok_reset = client.post("/admin/payments/reset", data={"confirm_text": "RESET"}, follow_redirects=True)
    assert b"sales dashboard reset" in ok_reset.data
    with app.app_context():
        assert PaymentRequest.query.count() == 0
        assert Purchase.query.count() == 0
        assert Project.query.count() == 1  # Projects stay completely safe!


def test_all_in_one_upload_project(app, client):
    _login_admin(client)
    page = client.get("/admin/upload")
    assert page.status_code == 200
    assert b"Google Drive" in page.data

    with app.app_context():
        cat = Category.query.filter_by(slug="arduino-projects").first()
        cat_id = cat.id

    drive_url = "https://drive.google.com/drive/folders/SECRET_FOLDER_XYZ"
    resp = client.post(
        "/admin/upload",
        data={
            "title": "Arduino Line Follower Robot",
            "category_id": cat_id,
            "price": "99.00",
            "short_description": "PID-based autonomous line following robot.",
            "resource_link": drive_url,
            "is_published": "on",
            "is_featured": "on",
            "thumbnail": (BytesIO(_png_bytes()), "robot.png"),
            "sample_images": (BytesIO(_png_bytes()), "shot1.png"),
            "source_code": (BytesIO(b"void setup(){}\nvoid loop(){}\n"), "robot.ino"),
            "simulation_files": (BytesIO(b"PK\x03\x04simarchive"), "proteus_sim.zip"),
            "project_reports": (BytesIO(b"%PDF-1.4\n%fake"), "report.pdf"),
        },
        content_type="multipart/form-data",
        follow_redirects=True,
    )
    assert resp.status_code == 200
    assert b"created with 4 uploaded file(s)" in resp.data

    with app.app_context():
        proj = Project.query.filter_by(title="Arduino Line Follower Robot").first()
        assert proj is not None
        assert proj.is_published is True
        assert proj.resource_link == drive_url
        assert proj.thumbnail_data is not None and len(proj.thumbnail_data) > 0
        assert ProjectFolder.query.filter_by(project_id=proj.id).count() == 6
        thumb_url = f"/media/project/{proj.id}/thumbnail"

        img = ProjectFile.query.filter_by(original_filename="shot1.png").first()
        ino = ProjectFile.query.filter_by(original_filename="robot.ino").first()
        sim = ProjectFile.query.filter_by(original_filename="proteus_sim.zip").first()
        pdf = ProjectFile.query.filter_by(original_filename="report.pdf").first()

        assert img.is_preview is True
        assert ino.is_preview is False
        assert sim.is_preview is False
        assert pdf.is_preview is False

    # Thumbnail served permanently from DB bytes
    t_resp = client.get(thumb_url)
    assert t_resp.status_code == 200
    assert t_resp.mimetype == "image/jpeg"

    # Drive link MUST be hidden before payment approval
    public_view = client.get("/projects/arduino-line-follower-robot")
    assert public_view.status_code == 200
    assert b"SECRET_FOLDER_XYZ" not in public_view.data
    assert b"Pay to Unlock" in public_view.data

    # Once unlocked in session, Drive link is revealed
    with client.session_transaction() as sess:
        sess["ef_unlocked_projects"] = [proj.id]
    unlocked_view = client.get("/projects/arduino-line-follower-robot")
    assert b"SECRET_FOLDER_XYZ" in unlocked_view.data
    assert b"Open Google Drive Files" in unlocked_view.data

