"""Admin 2FA (TOTP) encryption, QR generation, and backup-code helpers."""

import base64
from io import BytesIO
import secrets
from cryptography.fernet import Fernet, InvalidToken
from flask import current_app
import pyotp
import qrcode
from app.extensions import db
from app.models import AdminBackupCode, AdminUser
from app.utils.security import hash_password, verify_password


def _get_fernet() -> Fernet:
    key = (current_app.config.get("FERNET_KEY") or "").strip()
    if not key:
        raise RuntimeError(
            "FERNET_KEY is not configured in .env. Generate one with: "
            "python -c \"from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())\""
        )
    return Fernet(key.encode("utf-8"))


def encrypt_secret(raw_secret: str) -> str:
    return _get_fernet().encrypt(raw_secret.encode("utf-8")).decode("utf-8")


def decrypt_secret(encrypted_secret: str) -> str:
    try:
        return _get_fernet().decrypt(encrypted_secret.encode("utf-8")).decode("utf-8")
    except InvalidToken as exc:
        raise RuntimeError("Stored TOTP secret could not be decrypted. Check FERNET_KEY.") from exc


def generate_totp_secret() -> str:
    return pyotp.random_base32()


def build_totp_qr_data_uri(secret: str, username: str) -> str:
    issuer = current_app.config.get("SITE_NAME", "Electrofuse")
    uri = pyotp.TOTP(secret).provisioning_uri(name=username, issuer_name=issuer)
    img = qrcode.make(uri)
    buf = BytesIO()
    img.save(buf, format="PNG")
    encoded = base64.b64encode(buf.getvalue()).decode("ascii")
    return f"data:image/png;base64,{encoded}"


def build_upi_qr_png_bytes(upi_id: str, amount: str | float | None = None, payee_name: str = "Electrofuse", note: str = "") -> bytes:
    """Generate a real scannable UPI payment QR PNG in memory from a UPI ID."""
    from urllib.parse import quote

    pa = (upi_id or "").strip()
    params = [
        f"pa={quote(pa, safe='@._-')}",
        f"pn={quote((payee_name or 'Electrofuse').strip()[:50], safe='')}",
        "cu=INR",
    ]
    if amount is not None:
        try:
            amt_val = float(amount)
            if amt_val > 0:
                params.append(f"am={amt_val:.2f}")
        except (TypeError, ValueError):
            pass
    if note:
        params.append(f"tn={quote(note.strip()[:50], safe='')}")

    upi_uri = "upi://pay?" + "&".join(params)
    img = qrcode.make(upi_uri)
    buf = BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def verify_totp_code(secret: str, code: str) -> bool:
    cleaned = (code or "").strip().replace(" ", "").replace("-", "")
    if not cleaned.isdigit() or len(cleaned) != 6:
        return False
    return bool(pyotp.TOTP(secret).verify(cleaned, valid_window=1))


def generate_backup_codes(admin: AdminUser, count: int = 8) -> list[str]:
    """Replace existing backup codes with fresh one-time codes; return plaintext once."""
    AdminBackupCode.query.filter_by(admin_id=admin.id).delete()
    raw_codes: list[str] = []
    for _ in range(count):
        code = f"{secrets.token_hex(2).upper()}-{secrets.token_hex(2).upper()}"
        raw_codes.append(code)
        db.session.add(
            AdminBackupCode(admin_id=admin.id, code_hash=hash_password(code))
        )
    db.session.commit()
    return raw_codes


def consume_backup_code(admin: AdminUser, submitted_code: str) -> bool:
    """Verify and consume a single-use backup code."""
    from datetime import datetime, timezone

    candidate = (submitted_code or "").strip().upper()
    if not candidate:
        return False
    unused = AdminBackupCode.query.filter_by(admin_id=admin.id, used_at=None).all()
    for row in unused:
        if verify_password(row.code_hash, candidate):
            row.used_at = datetime.now(timezone.utc)
            db.session.commit()
            return True
    return False

