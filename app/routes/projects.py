"""Public project preview, Explorer folder viewer, UPI QR checkout, protected files, and user dashboard."""

from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from urllib.parse import parse_qs, urlparse
from flask import (
    Blueprint,
    abort,
    current_app,
    flash,
    redirect,
    render_template,
    request,
    send_file,
    session,
    url_for,
)
from flask_login import current_user, login_required
import re
from app.extensions import db, limiter
from app.models import PaymentRequest, Project, ProjectFile, ProjectFolder, Purchase, UserSession
from app.services.audit_service import get_setting
from app.services.auth_service import hash_token
from app.services.storage_service import (
    classify_extension,
    format_file_size,
    save_payment_screenshot,
)
from app.services.streaming_service import render_highlighted_code, stream_file_with_range
from app.utils.security import hash_password, resolve_safe_path, verify_password

projects_bp = Blueprint("projects", __name__)


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _get_published_project_or_404(slug: str) -> Project:
    project = Project.query.filter_by(slug=slug, is_published=True).first()
    if not project:
        abort(404)
    return project


def _user_purchase(user_id: int | None, project_id: int) -> Purchase | None:
    if not user_id:
        return None
    return Purchase.query.filter_by(user_id=user_id, project_id=project_id).first()


def _has_approved_access(project: Project) -> bool:
    if not current_user.is_authenticated:
        return False
    purchase = _user_purchase(current_user.id, project.id)
    return bool(purchase and purchase.status == "approved")


def _extract_youtube_embed_url(url: str) -> str | None:
    if not url:
        return None
    parsed = urlparse(url.strip())
    host = (parsed.hostname or "").lower()
    video_id = None
    if host in {"www.youtube.com", "youtube.com", "m.youtube.com"}:
        if parsed.path == "/watch":
            video_id = parse_qs(parsed.query).get("v", [None])[0]
        elif parsed.path.startswith("/embed/") or parsed.path.startswith("/shorts/"):
            video_id = parsed.path.split("/")[2]
    elif host == "youtu.be":
        video_id = parsed.path.lstrip("/").split("/")[0]
    if video_id and video_id.replace("-", "").replace("_", "").isalnum():
        return f"https://www.youtube-nocookie.com/embed/{video_id}"
    return None


def _build_breadcrumb(folder: ProjectFolder | None) -> list[ProjectFolder]:
    chain: list[ProjectFolder] = []
    curr = folder
    seen = set()
    while curr and curr.id not in seen:
        seen.add(curr.id)
        chain.append(curr)
        curr = curr.parent
    chain.reverse()
    return chain


@projects_bp.route("/projects/<slug>")
def project_detail(slug: str):
    """Public project preview + Windows Explorer-style folder viewer."""
    project = _get_published_project_or_404(slug)

    # Increment view count lightly
    project.view_count = (project.view_count or 0) + 1
    db.session.commit()

    folder_id = request.args.get("folder", type=int)
    current_folder = None
    if folder_id:
        current_folder = ProjectFolder.query.filter_by(
            id=folder_id, project_id=project.id
        ).first()
        if not current_folder:
            return redirect(url_for("projects.project_detail", slug=project.slug))

    search_q = request.args.get("q", "").strip().lower()
    view_mode = request.args.get("view", "grid").strip().lower()
    if view_mode not in {"grid", "list"}:
        view_mode = "grid"

    subfolders = (
        ProjectFolder.query.filter_by(
            project_id=project.id,
            parent_folder_id=current_folder.id if current_folder else None,
        )
        .order_by(ProjectFolder.folder_name.asc())
        .all()
    )

    files_q = ProjectFile.query.filter_by(
        project_id=project.id,
        folder_id=current_folder.id if current_folder else None,
        is_active=True,
    )
    if search_q:
        files_q = files_q.filter(ProjectFile.original_filename.ilike(f"%{search_q}%"))
    files = files_q.order_by(ProjectFile.created_at.desc()).all()

    root_folders = (
        ProjectFolder.query.filter_by(project_id=project.id, parent_folder_id=None)
        .order_by(ProjectFolder.folder_name.asc())
        .all()
    )

    unlocked = _has_approved_access(project)
    purchase = _user_purchase(current_user.id if current_user.is_authenticated else None, project.id)
    latest_payment = (
        PaymentRequest.query.filter_by(user_id=current_user.id, project_id=project.id)
        .order_by(PaymentRequest.created_at.desc())
        .first()
        if current_user.is_authenticated
        else None
    )

    components = [line.strip() for line in (project.components_list or "").splitlines() if line.strip()]
    preview_videos = ProjectFile.query.filter_by(
        project_id=project.id, is_preview=True, is_active=True
    ).filter(ProjectFile.file_extension.in_(["mp4", "webm"])).all()

    return render_template(
        "projects/detail.html",
        project=project,
        current_folder=current_folder,
        breadcrumbs=_build_breadcrumb(current_folder),
        root_folders=root_folders,
        subfolders=subfolders,
        files=files,
        search_q=search_q,
        view_mode=view_mode,
        unlocked=unlocked,
        purchase=purchase,
        latest_payment=latest_payment,
        components=components,
        preview_videos=preview_videos,
        youtube_embed=_extract_youtube_embed_url(project.youtube_url),
        format_size=format_file_size,
        classify_ext=classify_extension,
    )


@projects_bp.route("/projects/checkout/upi-qr")
@login_required
def checkout_upi_qr():
    """Serve the static UPI QR image privately to authenticated buyers on checkout."""
    if get_setting("upi_qr_enabled", "0") != "1":
        return "QR disabled", 404
    filename = get_setting("upi_qr_filename", "")
    if not filename:
        return "QR not configured", 404
    try:
        path = resolve_safe_path(Path(current_app.config["PRIVATE_QR_DIR"]), filename)
    except ValueError:
        return "Forbidden", 403
    if not path.is_file():
        return "Missing", 404
    response = send_file(path)
    response.headers["Cache-Control"] = "private, no-store"
    return response


@projects_bp.route("/projects/<slug>/checkout", methods=["GET", "POST"])
@login_required
@limiter.limit("15 per hour", methods=["POST"])
def checkout(slug: str):
    """Payment / Checkout section for a project (Free instant unlock or static UPI QR proof upload)."""
    project = _get_published_project_or_404(slug)
    purchase = _user_purchase(current_user.id, project.id)

    # Already unlocked -> go straight to the full Explorer project folder
    if purchase and purchase.status == "approved":
        flash("You already own this project. Opening your unlocked folder!", "info")
        return redirect(url_for("projects.project_detail", slug=project.slug))

    latest_payment = (
        PaymentRequest.query.filter_by(user_id=current_user.id, project_id=project.id)
        .order_by(PaymentRequest.created_at.desc())
        .first()
    )
    has_pending = bool(latest_payment and latest_payment.status == "pending")

    # Free project (₹0): skip QR payment entirely
    if project.is_free:
        if request.method == "POST":
            now = _utcnow()
            if not purchase:
                purchase = Purchase(
                    user_id=current_user.id,
                    project_id=project.id,
                    amount=Decimal("0.00"),
                    status="approved",
                    approved_at=now,
                )
                db.session.add(purchase)
            else:
                purchase.amount = Decimal("0.00")
                purchase.status = "approved"
                purchase.approved_at = now
            db.session.commit()
            flash(f"'{project.title}' has been added to your account for free!", "success")
            return redirect(url_for("projects.project_detail", slug=project.slug))

        return render_template(
            "projects/checkout.html",
            project=project,
            purchase=purchase,
            latest_payment=latest_payment,
            has_pending=False,
            qr_ready=False,
            upi_instructions="",
        )

    qr_ready = (
        get_setting("upi_qr_enabled", "0") == "1"
        and bool(get_setting("upi_qr_filename", ""))
    )
    upi_instructions = get_setting(
        "upi_instructions",
        "Scan the UPI QR code below using any UPI app, pay the exact INR amount shown, and upload a screenshot of your completed transaction. No UTR number is required.",
    )

    if request.method == "POST":
        if has_pending:
            flash("You already have a payment awaiting administrator verification for this project.", "warning")
            return redirect(url_for("projects.checkout", slug=project.slug))

        if not qr_ready:
            flash("Payments are temporarily unavailable because the UPI QR code is not configured yet.", "error")
            return redirect(url_for("projects.checkout", slug=project.slug))

        screenshot_file = request.files.get("payment_screenshot")
        try:
            saved_rel = save_payment_screenshot(screenshot_file, current_user.id, project.id)
        except ValueError as exc:
            flash(str(exc), "error")
            return render_template(
                "projects/checkout.html",
                project=project,
                purchase=purchase,
                latest_payment=latest_payment,
                has_pending=False,
                qr_ready=qr_ready,
                upi_instructions=upi_instructions,
            ), 400

        # Preserve exact backend project price at order creation
        order_amount = project.price
        if not purchase:
            purchase = Purchase(
                user_id=current_user.id,
                project_id=project.id,
                amount=order_amount,
                status="pending",
            )
            db.session.add(purchase)
            db.session.flush()
        else:
            purchase.amount = order_amount
            purchase.status = "pending"

        payment_req = PaymentRequest(
            purchase_id=purchase.id,
            user_id=current_user.id,
            project_id=project.id,
            amount=order_amount,
            screenshot_path=saved_rel,
            status="pending",
        )
        db.session.add(payment_req)
        db.session.commit()

        flash(
            "Payment screenshot submitted! Your request is Pending manual verification by the administrator.",
            "success",
        )
        return redirect(url_for("projects.checkout", slug=project.slug))

    return render_template(
        "projects/checkout.html",
        project=project,
        purchase=purchase,
        latest_payment=latest_payment,
        has_pending=has_pending,
        qr_ready=qr_ready,
        upi_instructions=upi_instructions,
    )


def _authorize_project_file(slug: str, file_id: int) -> tuple[Project, ProjectFile]:
    project = _get_published_project_or_404(slug)
    pf = ProjectFile.query.filter_by(
        id=file_id, project_id=project.id, is_active=True
    ).first()
    if not pf:
        abort(404)

    if not pf.is_preview and not _has_approved_access(project):
        abort(403)
    return project, pf


@projects_bp.route("/projects/<slug>/file/<int:file_id>/preview")
def view_file(slug: str, file_id: int):
    project = _get_published_project_or_404(slug)
    pf = ProjectFile.query.filter_by(
        id=file_id, project_id=project.id, is_active=True
    ).first()
    if not pf:
        abort(404)

    if not pf.is_preview and not _has_approved_access(project):
        flash("Purchase approval is required to open this protected resource.", "warning")
        return redirect(url_for("projects.checkout", slug=project.slug))

    group = classify_extension(pf.file_extension)
    disk_path = resolve_safe_path(
        Path(current_app.config["PRIVATE_PROJECTS_DIR"]), pf.storage_path
    )
    code_html = None
    code_css = None
    if (group == "code" or pf.file_extension in {"txt", "md", "csv"}) and disk_path.is_file():
        code_html, code_css = render_highlighted_code(disk_path, pf.original_filename)

    return render_template(
        "projects/file_viewer.html",
        project=project,
        file_obj=pf,
        group=group,
        code_html=code_html,
        code_css=code_css,
        format_size=format_file_size,
    )


@projects_bp.route("/projects/<slug>/file/<int:file_id>/stream")
def stream_file(slug: str, file_id: int):
    _project, pf = _authorize_project_file(slug, file_id)
    try:
        disk_path = resolve_safe_path(
            Path(current_app.config["PRIVATE_PROJECTS_DIR"]), pf.storage_path
        )
    except ValueError:
        abort(403)
    return stream_file_with_range(disk_path, pf.mime_type, inline_filename=pf.original_filename)


@projects_bp.route("/dashboard")
@login_required
def user_dashboard():
    """Customer dashboard: My Projects, Pending Payments, Purchase History, Profile & Sessions."""
    purchases = (
        Purchase.query.filter_by(user_id=current_user.id)
        .order_by(Purchase.created_at.desc())
        .all()
    )
    approved_purchases = [p for p in purchases if p.status == "approved"]
    pending_payments = (
        PaymentRequest.query.filter_by(user_id=current_user.id, status="pending")
        .order_by(PaymentRequest.created_at.desc())
        .all()
    )
    all_payments = (
        PaymentRequest.query.filter_by(user_id=current_user.id)
        .order_by(PaymentRequest.created_at.desc())
        .all()
    )
    active_sessions = (
        UserSession.query.filter_by(user_id=current_user.id, is_revoked=False)
        .order_by(UserSession.last_seen_at.desc())
        .all()
    )
    current_token = session.get("ef_session_token", "")
    current_token_hash = hash_token(current_token) if current_token else ""

    return render_template(
        "projects/dashboard.html",
        purchases=purchases,
        approved_purchases=approved_purchases,
        pending_payments=pending_payments,
        all_payments=all_payments,
        active_sessions=active_sessions,
        current_token_hash=current_token_hash,
    )


@projects_bp.route("/dashboard/profile", methods=["POST"])
@login_required
def update_profile():
    name = request.form.get("name", "").strip()
    if len(name) < 2 or len(name) > 120:
        flash("Name must be between 2 and 120 characters.", "error")
        return redirect(url_for("projects.user_dashboard"))
    current_user.name = name
    db.session.commit()
    flash("Profile name updated.", "success")
    return redirect(url_for("projects.user_dashboard"))


@projects_bp.route("/dashboard/password", methods=["POST"])
@login_required
@limiter.limit("10 per hour")
def change_password():
    current_pw = request.form.get("current_password", "")
    new_pw = request.form.get("new_password", "")
    confirm_pw = request.form.get("confirm_password", "")

    if current_user.password_hash:
        if not verify_password(current_user.password_hash, current_pw):
            flash("Current password is incorrect.", "error")
            return redirect(url_for("projects.user_dashboard"))

    if len(new_pw) < 8 or not re.search(r"[A-Za-z]", new_pw) or not re.search(r"\d", new_pw):
        flash("New password must be at least 8 characters and include a letter and a number.", "error")
        return redirect(url_for("projects.user_dashboard"))

    if new_pw != confirm_pw:
        flash("New password and confirmation do not match.", "error")
        return redirect(url_for("projects.user_dashboard"))

    current_user.password_hash = hash_password(new_pw)
    # Revoke all OTHER active sessions for security
    current_token = session.get("ef_session_token", "")
    current_hash = hash_token(current_token) if current_token else ""
    UserSession.query.filter(
        UserSession.user_id == current_user.id,
        UserSession.is_revoked.is_(False),
        UserSession.session_token_hash != current_hash,
    ).update({"is_revoked": True}, synchronize_session=False)
    db.session.commit()
    flash("Password updated and other active sessions signed out.", "success")
    return redirect(url_for("projects.user_dashboard"))


@projects_bp.route("/dashboard/sessions/<int:session_id>/revoke", methods=["POST"])
@login_required
def revoke_session(session_id: int):
    rec = UserSession.query.filter_by(id=session_id, user_id=current_user.id, is_revoked=False).first()
    if not rec:
        flash("Session not found.", "warning")
        return redirect(url_for("projects.user_dashboard"))
    rec.is_revoked = True
    db.session.commit()
    flash("Session revoked.", "success")
    return redirect(url_for("projects.user_dashboard"))


@projects_bp.route("/dashboard/sessions/revoke-others", methods=["POST"])
@login_required
def revoke_other_sessions():
    current_token = session.get("ef_session_token", "")
    current_hash = hash_token(current_token) if current_token else ""
    count = UserSession.query.filter(
        UserSession.user_id == current_user.id,
        UserSession.is_revoked.is_(False),
        UserSession.session_token_hash != current_hash,
    ).update({"is_revoked": True}, synchronize_session=False)
    db.session.commit()
    flash(f"Signed out {count} other active session(s).", "info")
    return redirect(url_for("projects.user_dashboard"))
