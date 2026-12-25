"""Dedicated Admin authentication and TOTP 2FA routes."""

from datetime import datetime, timedelta, timezone
from flask import current_app, flash, g, redirect, render_template, request, session, url_for
from app.extensions import db, limiter
from app.models import AdminUser
from app.routes.admin import admin_bp, admin_required, get_current_admin
from app.services.audit_service import log_admin_action
from app.services.totp_service import (
    build_totp_qr_data_uri,
    consume_backup_code,
    decrypt_secret,
    encrypt_secret,
    generate_backup_codes,
    generate_totp_secret,
    verify_totp_code,
)
from app.utils.security import password_needs_rehash, hash_password, verify_password

MAX_FAILED_ATTEMPTS = 5
LOCKOUT_MINUTES = 15


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _ensure_utc(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)


@admin_bp.route("/login", methods=["GET", "POST"])
@limiter.limit("10 per minute", methods=["POST"])
def login():
    if get_current_admin():
        return redirect(url_for("admin.dashboard"))

    if request.method == "POST":
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")
        admin = AdminUser.query.filter_by(username=username).first()

        if admin and admin.locked_until and _ensure_utc(admin.locked_until) > _utcnow():
            log_admin_action(admin.id, "admin_login_blocked_lockout", "admin_user", admin.id)
            flash("Account is temporarily locked due to repeated failed attempts. Try again later.", "error")
            return render_template("admin/auth_login.html"), 423

        if not admin or not admin.is_active or not verify_password(admin.password_hash, password):
            if admin:
                admin.failed_login_attempts = (admin.failed_login_attempts or 0) + 1
                if admin.failed_login_attempts >= MAX_FAILED_ATTEMPTS:
                    admin.locked_until = _utcnow() + timedelta(minutes=LOCKOUT_MINUTES)
                db.session.commit()
                log_admin_action(admin.id, "admin_login_failed", "admin_user", admin.id)
            else:
                log_admin_action(None, "admin_login_failed", "admin_user", None, f"username={username}")
            flash("Invalid administrator credentials.", "error")
            return render_template("admin/auth_login.html"), 401

        # Reset lockout counters on valid password
        admin.failed_login_attempts = 0
        admin.locked_until = None
        if password_needs_rehash(admin.password_hash):
            admin.password_hash = hash_password(password)
        db.session.commit()

        if admin.two_factor_enabled and admin.totp_secret_encrypted:
            session.pop("ef_admin_id", None)
            session["ef_admin_pending_2fa_id"] = admin.id
            return redirect(url_for("admin.verify_2fa"))

        session.pop("ef_admin_pending_2fa_id", None)
        session["ef_admin_id"] = admin.id
        session.permanent = True
        admin.last_login_at = _utcnow()
        db.session.commit()
        log_admin_action(admin.id, "admin_login_success", "admin_user", admin.id, "2FA disabled")
        flash(f"Signed in as administrator {admin.username}.", "success")
        return redirect(url_for("admin.dashboard"))

    return render_template("admin/auth_login.html")


@admin_bp.route("/verify-2fa", methods=["GET", "POST"])
@limiter.limit("10 per minute", methods=["POST"])
def verify_2fa():
    pending_id = session.get("ef_admin_pending_2fa_id")
    if not pending_id:
        return redirect(url_for("admin.login"))

    admin = db.session.get(AdminUser, int(pending_id))
    if not admin or not admin.is_active:
        session.pop("ef_admin_pending_2fa_id", None)
        return redirect(url_for("admin.login"))

    if request.method == "POST":
        code = request.form.get("code", "").strip()
        try:
            secret = decrypt_secret(admin.totp_secret_encrypted or "")
        except RuntimeError as exc:
            flash(str(exc), "error")
            return render_template("admin/auth_2fa.html"), 500

        verified = verify_totp_code(secret, code)
        used_backup = False
        if not verified:
            verified = consume_backup_code(admin, code)
            used_backup = verified

        if not verified:
            log_admin_action(admin.id, "admin_2fa_failed", "admin_user", admin.id)
            flash("Invalid 6-digit authenticator code or backup recovery code.", "error")
            return render_template("admin/auth_2fa.html"), 401

        session.pop("ef_admin_pending_2fa_id", None)
        session["ef_admin_id"] = admin.id
        session.permanent = True
        admin.last_login_at = _utcnow()
        db.session.commit()
        log_admin_action(
            admin.id,
            "admin_login_success",
            "admin_user",
            admin.id,
            "via backup code" if used_backup else "via TOTP",
        )
        flash("Two-factor authentication verified.", "success")
        return redirect(url_for("admin.dashboard"))

    return render_template("admin/auth_2fa.html")


@admin_bp.route("/logout", methods=["POST"])
@admin_required
def logout():
    admin = g.current_admin
    log_admin_action(admin.id, "admin_logout", "admin_user", admin.id)
    session.pop("ef_admin_id", None)
    session.pop("ef_admin_pending_2fa_id", None)
    session.pop("ef_admin_enroll_secret", None)
    flash("Signed out of the Admin Portal.", "info")
    return redirect(url_for("admin.login"))


@admin_bp.route("/security/2fa", methods=["GET", "POST"])
@admin_required
def security_2fa():
    admin = g.current_admin
    fernet_ready = bool((current_app.config.get("FERNET_KEY") or "").strip())
    backup_codes = None
    qr_data_uri = None
    pending_secret = session.get("ef_admin_enroll_secret")

    if request.method == "POST":
        action = request.form.get("action", "")

        if action == "start_enroll":
            if not fernet_ready:
                flash("FERNET_KEY is missing in .env. Add it before enabling 2FA.", "error")
            else:
                pending_secret = generate_totp_secret()
                session["ef_admin_enroll_secret"] = pending_secret
                flash("Scan the QR code in Google Authenticator and enter the 6-digit code to activate 2FA.", "info")

        elif action == "confirm_enroll":
            code = request.form.get("code", "")
            if not pending_secret or not fernet_ready:
                flash("Enrollment session expired. Click Start 2FA Setup again.", "warning")
            elif verify_totp_code(pending_secret, code):
                admin.totp_secret_encrypted = encrypt_secret(pending_secret)
                admin.two_factor_enabled = True
                db.session.commit()
                backup_codes = generate_backup_codes(admin)
                session.pop("ef_admin_enroll_secret", None)
                pending_secret = None
                log_admin_action(admin.id, "admin_2fa_enabled", "admin_user", admin.id)
                flash("2FA is now active! Save these one-time backup codes safely.", "success")
            else:
                flash("That 6-digit code did not match. Check your phone clock and try again.", "error")

        elif action == "disable_2fa":
            password = request.form.get("password", "")
            if not verify_password(admin.password_hash, password):
                flash("Incorrect administrator password.", "error")
            else:
                admin.two_factor_enabled = False
                admin.totp_secret_encrypted = None
                db.session.commit()
                log_admin_action(admin.id, "admin_2fa_disabled", "admin_user", admin.id)
                flash("2FA has been disabled for your admin account.", "warning")

    if pending_secret and fernet_ready:
        qr_data_uri = build_totp_qr_data_uri(pending_secret, admin.username)

    return render_template(
        "admin/security_2fa.html",
        admin=admin,
        fernet_ready=fernet_ready,
        pending_secret=pending_secret,
        qr_data_uri=qr_data_uri,
        backup_codes=backup_codes,
    )

