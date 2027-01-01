"""Public project preview, Explorer folder viewer, guest UPI QR checkout, protected files, and orders."""

from datetime import datetime, timezone
from urllib.parse import parse_qs, urlparse
from flask import (
    Blueprint,
    abort,
    flash,
    redirect,
    render_template,
    request,
    session,
    url_for,
)
from app.extensions import db, limiter
from app.models import PaymentRequest, Project, ProjectFile, ProjectFolder, Purchase, User
from app.services.audit_service import get_setting
from app.services.storage_service import (
    classify_extension,
    compress_payment_screenshot_bytes,
    format_file_size,
)
from app.services.streaming_service import (
    render_highlighted_code_from_storage,
    serve_stored_asset,
    stream_project_file,
)

projects_bp = Blueprint("projects", __name__)


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _get_published_project_or_404(slug: str) -> Project:
    project = Project.query.filter_by(slug=slug, is_published=True).first()
    if not project:
        abort(404)
    return project


def _guest_unlocked_ids() -> list[int]:
    raw = session.get("ef_unlocked_projects", [])
    return [int(x) for x in raw if str(x).isdigit()]


def _mark_guest_unlocked(project_id: int) -> None:
    ids = _guest_unlocked_ids()
    if project_id not in ids:
        ids.append(project_id)
        session["ef_unlocked_projects"] = ids
        session.permanent = True


def _guest_payment_map() -> dict[str, int]:
    raw = session.get("ef_payment_request_ids", {})
    return raw if isinstance(raw, dict) else {}


def _latest_guest_payment(project_id: int) -> PaymentRequest | None:
    pr_id = _guest_payment_map().get(str(project_id))
    if not pr_id:
        return None
    return db.session.get(PaymentRequest, int(pr_id))


def _record_guest_payment(project_id: int, payment_req_id: int) -> None:
    pmap = dict(_guest_payment_map())
    pmap[str(project_id)] = int(payment_req_id)
    session["ef_payment_request_ids"] = pmap
    session.permanent = True


def _has_approved_access(project: Project) -> bool:
    if project.id in _guest_unlocked_ids():
        return True
    pr = _latest_guest_payment(project.id)
    if pr and pr.status == "approved":
        _mark_guest_unlocked(project.id)
        return True
    return False


def _get_or_create_guest_buyer(name: str, email: str) -> User:
    normalized = email.strip().lower()
    existing = User.query.filter_by(email=normalized).first()
    if existing:
        if name and existing.name != name:
            existing.name = name[:120]
            db.session.commit()
        return existing

    buyer = User(
        name=(name or normalized.split("@")[0])[:120],
        email=normalized,
        password_hash=None,
        email_verified=False,
        is_active=True,
    )
    db.session.add(buyer)
    db.session.flush()
    return buyer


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
    latest_payment = _latest_guest_payment(project.id)

    components = [line.strip() for line in (project.components_list or "").splitlines() if line.strip()]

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
        purchase=None,
        latest_payment=latest_payment,
        components=components,
        youtube_embed=_extract_youtube_embed_url(project.youtube_url),
        format_size=format_file_size,
        classify_ext=classify_extension,
    )


@projects_bp.route("/projects/checkout/upi-qr")
def checkout_upi_qr():
    """Serve the static UPI QR image from DB (uploaded PNG or generated from UPI ID) or local disk."""
    import base64
    from flask import Response, current_app
    from app.services.totp_service import build_upi_qr_png_bytes

    if get_setting("upi_qr_enabled", "0") != "1":
        return "QR disabled", 404
    qr_b64 = get_setting("upi_qr_b64", "")
    if qr_b64:
        return Response(
            base64.b64decode(qr_b64),
            status=200,
            mimetype="image/png",
            headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"},
        )
    upi_id = get_setting("upi_id", "")
    if upi_id:
        project_slug = request.args.get("project", "").strip()
        amount = None
        note = "Electrofuse"
        if project_slug:
            proj = Project.query.filter_by(slug=project_slug, is_published=True).first()
            if proj:
                amount = proj.price
                note = proj.title
        png_bytes = build_upi_qr_png_bytes(
            upi_id,
            amount=amount,
            payee_name=current_app.config.get("SITE_NAME", "Electrofuse"),
            note=note,
        )
        return Response(
            png_bytes,
            status=200,
            mimetype="image/png",
            headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"},
        )
    filename = get_setting("upi_qr_filename", "")
    if not filename:
        return "QR not configured", 404
    return serve_stored_asset(
        prefix="qr",
        local_dir_key="PRIVATE_QR_DIR",
        relative_path=filename,
        mime_type="image/png",
        cache_control="private, no-store",
    )


@projects_bp.route("/projects/<slug>/checkout", methods=["GET", "POST"])
@limiter.limit("20 per hour", methods=["POST"])
def checkout(slug: str):
    """No-login checkout: instant free unlock OR static UPI QR payment screenshot submission."""
    project = _get_published_project_or_404(slug)

    if _has_approved_access(project):
        flash("This project is unlocked! Opening your project folder.", "info")
        return redirect(url_for("projects.project_detail", slug=project.slug))

    latest_payment = _latest_guest_payment(project.id)
    has_pending = bool(latest_payment and latest_payment.status == "pending")

    # Free project (₹0): 1-click instant unlock without login
    if project.is_free:
        if request.method == "POST":
            _mark_guest_unlocked(project.id)
            flash(f"'{project.title}' is now unlocked!", "success")
            return redirect(url_for("projects.project_detail", slug=project.slug))

        return render_template(
            "projects/checkout.html",
            project=project,
            latest_payment=latest_payment,
            has_pending=False,
            qr_ready=False,
            upi_instructions="",
            form_data={},
        )

    has_uploaded_qr = (
        bool(get_setting("upi_qr_b64", ""))
        or bool(get_setting("upi_id", ""))
        or bool(get_setting("upi_qr_filename", ""))
    )
    qr_ready = get_setting("upi_qr_enabled", "0") == "1" and has_uploaded_qr
    upi_qr_url = ""
    upi_instructions = get_setting(
        "upi_instructions",
        "Scan the UPI QR code below using any UPI app, pay the exact INR amount shown, enter your name and email, and upload a screenshot of the completed payment. No login or UTR number required.",
    )

    if request.method == "POST":
        if has_pending:
            flash("A payment screenshot is already awaiting verification for this project.", "warning")
            return redirect(url_for("projects.checkout", slug=project.slug))

        if not qr_ready:
            flash("Payments are temporarily unavailable because the UPI QR code is not configured yet.", "error")
            return redirect(url_for("projects.checkout", slug=project.slug))

        buyer_name = request.form.get("buyer_name", "").strip()
        buyer_email = request.form.get("buyer_email", "").strip().lower()
        form_data = {"buyer_name": buyer_name, "buyer_email": buyer_email}

        if len(buyer_name) < 2 or len(buyer_name) > 120:
            flash("Please enter your name (2–120 characters).", "error")
            return render_template(
                "projects/checkout.html",
                project=project,
                latest_payment=latest_payment,
                has_pending=False,
                qr_ready=qr_ready,
                has_uploaded_qr=has_uploaded_qr,
                upi_qr_url=upi_qr_url,
                upi_id="",
                upi_instructions=upi_instructions,
                form_data=form_data,
            ), 400

        if "@" not in buyer_email or "." not in buyer_email or len(buyer_email) > 255:
            flash("Please enter a valid email address so the admin can identify your order.", "error")
            return render_template(
                "projects/checkout.html",
                project=project,
                latest_payment=latest_payment,
                has_pending=False,
                qr_ready=qr_ready,
                has_uploaded_qr=has_uploaded_qr,
                upi_qr_url=upi_qr_url,
                upi_id="",
                upi_instructions=upi_instructions,
                form_data=form_data,
            ), 400

        buyer = _get_or_create_guest_buyer(buyer_name, buyer_email)

        screenshot_file = request.files.get("payment_screenshot")
        try:
            screenshot_bytes = compress_payment_screenshot_bytes(screenshot_file)
        except ValueError as exc:
            flash(str(exc), "error")
            return render_template(
                "projects/checkout.html",
                project=project,
                latest_payment=latest_payment,
                has_pending=False,
                qr_ready=qr_ready,
                has_uploaded_qr=has_uploaded_qr,
                upi_qr_url=upi_qr_url,
                upi_id="",
                upi_instructions=upi_instructions,
                form_data=form_data,
            ), 400

        order_amount = project.price
        purchase = Purchase.query.filter_by(user_id=buyer.id, project_id=project.id).first()
        if not purchase:
            purchase = Purchase(
                user_id=buyer.id,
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
            user_id=buyer.id,
            project_id=project.id,
            amount=order_amount,
            screenshot_path="db",
            screenshot_data=screenshot_bytes,
            status="pending",
        )
        db.session.add(payment_req)
        db.session.commit()

        _record_guest_payment(project.id, payment_req.id)

        flash(
            "Payment screenshot submitted! Once the administrator approves it, your project folder will unlock on this browser.",
            "success",
        )
        return redirect(url_for("projects.checkout", slug=project.slug))

    return render_template(
        "projects/checkout.html",
        project=project,
        latest_payment=latest_payment,
        has_pending=has_pending,
        qr_ready=qr_ready,
        has_uploaded_qr=has_uploaded_qr,
        upi_qr_url=upi_qr_url,
        upi_id="",
        upi_instructions=upi_instructions,
        form_data={},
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
        flash("Payment approval is required to open this protected resource.", "warning")
        return redirect(url_for("projects.checkout", slug=project.slug))

    group = classify_extension(pf.file_extension)
    code_html = None
    code_css = None
    if group == "code" or pf.file_extension in {"txt", "md", "csv"}:
        code_html, code_css = render_highlighted_code_from_storage(pf.storage_path, pf.original_filename)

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
    return stream_project_file(pf.storage_path, pf.mime_type, inline_filename=pf.original_filename)


@projects_bp.route("/dashboard")
def user_dashboard():
    """No-login My Orders page backed by this browser's session."""
    pmap = _guest_payment_map()
    all_payments = []
    for pr_id in pmap.values():
        pr = db.session.get(PaymentRequest, int(pr_id))
        if pr:
            all_payments.append(pr)
            if pr.status == "approved":
                _mark_guest_unlocked(pr.project_id)
    all_payments.sort(key=lambda r: r.created_at, reverse=True)

    unlocked_ids = _guest_unlocked_ids()
    unlocked_projects = (
        Project.query.filter(Project.id.in_(unlocked_ids)).all()
        if unlocked_ids
        else []
    )
    pending_payments = [p for p in all_payments if p.status == "pending"]

    return render_template(
        "projects/dashboard.html",
        unlocked_projects=unlocked_projects,
        pending_payments=pending_payments,
        all_payments=all_payments,
    )
