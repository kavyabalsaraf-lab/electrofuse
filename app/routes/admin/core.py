"""Admin Dashboard, Projects, Categories, Pricing, Payments, Users, QR, Settings, Logs."""

from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from flask import (
    flash,
    g,
    redirect,
    render_template,
    request,
    url_for,
)
from sqlalchemy import func
from app.extensions import db
from app.models import (
    AuditLog,
    Category,
    ContactMessage,
    PaymentRequest,
    Project,
    ProjectFile,
    ProjectFolder,
    Purchase,
    User,
)
from app.routes.admin import admin_bp, admin_required
from app.services.audit_service import get_setting, log_admin_action, set_setting
from app.services.storage_service import (
    all_allowed_extensions_sorted,
    compress_qr_bytes,
    compress_thumbnail_bytes,
    delete_private_project_file,
    delete_public_thumbnail as _delete_public_thumbnail,
    delete_upi_qr_file,
)
from app.services.streaming_service import serve_stored_asset
from app.utils.security import safe_slug


def _parse_inr_price(raw_value: str) -> Decimal:
    text = (raw_value or "0").strip()
    try:
        price = Decimal(text)
    except InvalidOperation as exc:
        raise ValueError("Please enter a valid numeric INR price.") from exc
    if price.is_nan() or price.is_infinite() or price < 0:
        raise ValueError("Price must be a non-negative number (₹0 or greater).")
    if price > Decimal("999999.99"):
        raise ValueError("Price exceeds the maximum allowed limit.")
    return price.quantize(Decimal("0.01"))


def _unique_project_slug(base_title: str, exclude_id: int | None = None) -> str:
    slug = safe_slug(base_title)
    candidate = slug
    suffix = 2
    while True:
        q = Project.query.filter_by(slug=candidate)
        if exclude_id is not None:
            q = q.filter(Project.id != exclude_id)
        if not q.first():
            return candidate
        candidate = f"{slug}-{suffix}"
        suffix += 1


# 1. Dashboard Overview
@admin_bp.route("/")
@admin_bp.route("/dashboard")
@admin_required
def dashboard():
    total_projects = Project.query.count()
    published_projects = Project.query.filter_by(is_published=True).count()
    total_users = User.query.count()
    approved_purchases = Purchase.query.filter_by(status="approved").count()
    pending_payments = PaymentRequest.query.filter_by(status="pending").count()
    rejected_payments = PaymentRequest.query.filter_by(status="rejected").count()
    unread_messages = ContactMessage.query.filter_by(is_read=False).count()

    gross_sales = (
        db.session.query(func.coalesce(func.sum(Purchase.amount), 0))
        .filter(Purchase.status == "approved")
        .scalar()
    )

    recent_purchases = (
        Purchase.query.order_by(Purchase.created_at.desc()).limit(6).all()
    )
    recent_projects = (
        Project.query.order_by(Project.created_at.desc()).limit(6).all()
    )

    return render_template(
        "admin/dashboard.html",
        total_projects=total_projects,
        published_projects=published_projects,
        total_users=total_users,
        approved_purchases=approved_purchases,
        pending_payments=pending_payments,
        rejected_payments=rejected_payments,
        unread_messages=unread_messages,
        gross_sales=gross_sales,
        recent_purchases=recent_purchases,
        recent_projects=recent_projects,
    )


# 2. Project Management
@admin_bp.route("/projects")
@admin_required
def projects():
    search = request.args.get("q", "").strip()
    stmt = Project.query
    if search:
        stmt = stmt.filter(Project.title.ilike(f"%{search}%"))
    items = stmt.order_by(Project.created_at.desc()).all()
    return render_template("admin/projects.html", projects=items, search=search)


@admin_bp.route("/projects/new", methods=["GET", "POST"])
@admin_required
def project_create():
    categories = Category.query.order_by(Category.display_order, Category.name).all()
    if request.method == "POST":
        title = request.form.get("title", "").strip()
        short_desc = request.form.get("short_description", "").strip()
        description = request.form.get("description", "").strip()
        objective = request.form.get("objective", "").strip()
        working_principle = request.form.get("working_principle", "").strip()
        components_list = request.form.get("components_list", "").strip()
        technology = request.form.get("technology", "").strip()
        microcontroller = request.form.get("microcontroller", "").strip()
        keywords = request.form.get("keywords", "").strip()
        youtube_url = request.form.get("youtube_url", "").strip()
        resource_link = request.form.get("resource_link", "").strip()
        if resource_link and not (resource_link.startswith("https://") or resource_link.startswith("http://")):
            errors.append("Google Drive / Resource Link must start with https:// or http://")
        category_id = request.form.get("category_id", type=int)
        is_published = bool(request.form.get("is_published"))
        is_featured = bool(request.form.get("is_featured"))

        errors = []
        if len(title) < 3 or len(title) > 180:
            errors.append("Project title must be between 3 and 180 characters.")
        category = db.session.get(Category, category_id) if category_id else None
        if not category:
            errors.append("Please select a valid category.")
        try:
            price = _parse_inr_price(request.form.get("price", "0"))
        except ValueError as exc:
            price = Decimal("0.00")
            errors.append(str(exc))

        thumbnail_url = request.form.get("thumbnail_url", "").strip()
        if thumbnail_url and not (thumbnail_url.startswith("https://") or thumbnail_url.startswith("http://")):
            errors.append("Thumbnail URL must start with https:// or http://")

        thumbnail_data = None
        thumb_file = request.files.get("thumbnail")
        if thumb_file and thumb_file.filename:
            try:
                thumbnail_data = compress_thumbnail_bytes(thumb_file)
            except ValueError as exc:
                errors.append(str(exc))

        if errors:
            for err in errors:
                flash(err, "error")
            return render_template("admin/project_form.html", project=None, categories=categories), 400

        project = Project(
            title=title,
            slug=_unique_project_slug(title),
            short_description=short_desc[:320],
            description=description,
            objective=objective,
            working_principle=working_principle,
            components_list=components_list,
            technology=technology[:180],
            microcontroller=microcontroller[:120],
            keywords=keywords[:500],
            youtube_url=youtube_url[:500],
            resource_link=resource_link[:500],
            thumbnail=None,
            thumbnail_url=thumbnail_url[:500],
            thumbnail_data=thumbnail_data,
            category_id=category.id,
            price=price,
            is_published=is_published,
            is_featured=is_featured,
        )
        db.session.add(project)
        db.session.flush()

        # Optionally create default Explorer folders right away
        if request.form.get("create_default_folders"):
            defaults = [
                ("Sample Images", True),
                ("Source Code", False),
                ("Circuit Diagrams", False),
                ("PCB Design", False),
                ("Simulation Files", False),
                ("Project Report", False),
            ]
            for folder_name, is_preview in defaults:
                db.session.add(
                    ProjectFolder(
                        project_id=project.id,
                        parent_folder_id=None,
                        folder_name=folder_name,
                        is_preview=is_preview,
                    )
                )

        db.session.commit()
        log_admin_action(
            g.current_admin.id,
            "project_created",
            "project",
            project.id,
            f"title={project.title}, price=₹{project.price}",
        )
        flash("Project created! You can now upload videos, code, and simulation files.", "success")
        return redirect(url_for("admin.file_manager", project_id=project.id))

    return render_template("admin/project_form.html", project=None, categories=categories)


@admin_bp.route("/projects/<int:project_id>/edit", methods=["GET", "POST"])
@admin_required
def project_edit(project_id: int):
    project = db.session.get(Project, project_id)
    if not project:
        flash("Project not found.", "error")
        return redirect(url_for("admin.projects"))

    categories = Category.query.order_by(Category.display_order, Category.name).all()
    if request.method == "POST":
        title = request.form.get("title", "").strip()
        category_id = request.form.get("category_id", type=int)
        category = db.session.get(Category, category_id) if category_id else None

        errors = []
        if len(title) < 3 or len(title) > 180:
            errors.append("Project title must be between 3 and 180 characters.")
        if not category:
            errors.append("Please select a valid category.")
        try:
            price = _parse_inr_price(request.form.get("price", "0"))
        except ValueError as exc:
            price = project.price
            errors.append(str(exc))

        thumbnail_url = request.form.get("thumbnail_url", "").strip()
        if thumbnail_url and not (thumbnail_url.startswith("https://") or thumbnail_url.startswith("http://")):
            errors.append("Thumbnail URL must start with https:// or http://")

        new_thumb_data = None
        thumb_file = request.files.get("thumbnail")
        if thumb_file and thumb_file.filename:
            try:
                new_thumb_data = compress_thumbnail_bytes(thumb_file)
            except ValueError as exc:
                errors.append(str(exc))

        if errors:
            for err in errors:
                flash(err, "error")
            return render_template("admin/project_form.html", project=project, categories=categories), 400

        if new_thumb_data:
            _delete_public_thumbnail(project.thumbnail)
            project.thumbnail = None
            project.thumbnail_data = new_thumb_data
        project.thumbnail_url = thumbnail_url[:500]

        if title != project.title:
            project.title = title
            project.slug = _unique_project_slug(title, exclude_id=project.id)

        project.short_description = request.form.get("short_description", "").strip()[:320]
        project.description = request.form.get("description", "").strip()
        project.objective = request.form.get("objective", "").strip()
        project.working_principle = request.form.get("working_principle", "").strip()
        project.components_list = request.form.get("components_list", "").strip()
        project.technology = request.form.get("technology", "").strip()[:180]
        project.microcontroller = request.form.get("microcontroller", "").strip()[:120]
        project.keywords = request.form.get("keywords", "").strip()[:500]
        project.youtube_url = request.form.get("youtube_url", "").strip()[:500]
        resource_link = request.form.get("resource_link", "").strip()
        if resource_link and not (resource_link.startswith("https://") or resource_link.startswith("http://")):
            flash("Google Drive / Resource Link must start with https:// or http://", "error")
            return render_template("admin/project_form.html", project=project, categories=categories), 400
        project.resource_link = resource_link[:500]
        project.category_id = category.id
        project.price = price
        project.is_published = bool(request.form.get("is_published"))
        project.is_featured = bool(request.form.get("is_featured"))

        db.session.commit()
        log_admin_action(g.current_admin.id, "project_updated", "project", project.id, f"title={project.title}")
        flash("Project details saved.", "success")
        return redirect(url_for("admin.projects"))

    return render_template("admin/project_form.html", project=project, categories=categories)


@admin_bp.route("/projects/<int:project_id>/toggle-publish", methods=["POST"])
@admin_required
def project_toggle_publish(project_id: int):
    project = db.session.get(Project, project_id)
    if not project:
        flash("Project not found.", "error")
        return redirect(url_for("admin.projects"))
    project.is_published = not project.is_published
    db.session.commit()
    log_admin_action(
        g.current_admin.id,
        "project_published" if project.is_published else "project_unpublished",
        "project",
        project.id,
    )
    flash(
        f"'{project.title}' is now {'published' if project.is_published else 'unpublished'}.",
        "success",
    )
    return redirect(url_for("admin.projects"))


@admin_bp.route("/projects/<int:project_id>/delete", methods=["POST"])
@admin_required
def project_delete(project_id: int):
    project = db.session.get(Project, project_id)
    if not project:
        flash("Project not found.", "error")
        return redirect(url_for("admin.projects"))

    if Purchase.query.filter_by(project_id=project.id).first():
        flash("Cannot delete a project with existing purchase records. Unpublish it instead.", "warning")
        return redirect(url_for("admin.projects"))

    title = project.title
    files = ProjectFile.query.filter_by(project_id=project.id).all()
    for pf in files:
        delete_private_project_file(pf.storage_path)
    _delete_public_thumbnail(project.thumbnail)

    db.session.delete(project)
    db.session.commit()
    log_admin_action(g.current_admin.id, "project_deleted", "project", project_id, f"title={title}")
    flash(f"Deleted project '{title}' and its stored files.", "success")
    return redirect(url_for("admin.projects"))


# 3. Category Management
@admin_bp.route("/categories", methods=["GET", "POST"])
@admin_required
def categories():
    if request.method == "POST":
        action = request.form.get("action", "create")
        if action == "create":
            name = request.form.get("name", "").strip()
            description = request.form.get("description", "").strip()
            icon_name = request.form.get("icon_name", "chip").strip() or "chip"
            if len(name) < 2 or len(name) > 120:
                flash("Category name must be between 2 and 120 characters.", "error")
            else:
                slug = safe_slug(name)
                if Category.query.filter_by(slug=slug).first():
                    flash("A category with that name already exists.", "warning")
                else:
                    cat = Category(
                        name=name,
                        slug=slug,
                        description=description,
                        icon_name=icon_name,
                        display_order=Category.query.count() + 1,
                    )
                    db.session.add(cat)
                    db.session.commit()
                    log_admin_action(g.current_admin.id, "category_created", "category", cat.id, name)
                    flash(f"Category '{name}' created.", "success")
        elif action == "delete":
            cat_id = request.form.get("category_id", type=int)
            cat = db.session.get(Category, cat_id) if cat_id else None
            if not cat:
                flash("Category not found.", "error")
            elif cat.projects.count() > 0:
                flash("Cannot delete a category that still contains projects.", "warning")
            else:
                name = cat.name
                db.session.delete(cat)
                db.session.commit()
                log_admin_action(g.current_admin.id, "category_deleted", "category", cat_id, name)
                flash(f"Deleted category '{name}'.", "success")
        return redirect(url_for("admin.categories"))

    items = Category.query.order_by(Category.display_order, Category.name).all()
    counts = dict(
        db.session.query(Project.category_id, func.count(Project.id))
        .group_by(Project.category_id)
        .all()
    )
    return render_template("admin/categories.html", categories=items, counts=counts)


# 4. Pricing Management
@admin_bp.route("/pricing", methods=["GET", "POST"])
@admin_required
def pricing():
    if request.method == "POST":
        project_id = request.form.get("project_id", type=int)
        project = db.session.get(Project, project_id) if project_id else None
        if not project:
            flash("Project not found.", "error")
            return redirect(url_for("admin.pricing"))
        try:
            new_price = _parse_inr_price(request.form.get("price", "0"))
        except ValueError as exc:
            flash(str(exc), "error")
            return redirect(url_for("admin.pricing"))

        old_price = project.price
        project.price = new_price
        db.session.commit()
        log_admin_action(
            g.current_admin.id,
            "price_updated",
            "project",
            project.id,
            f"₹{old_price} -> ₹{new_price}",
        )
        flash(f"Updated price for '{project.title}' to ₹{new_price}.", "success")
        return redirect(url_for("admin.pricing"))

    items = Project.query.order_by(Project.title.asc()).all()
    return render_template("admin/pricing.html", projects=items)


# 5. Payment Verification Queue
@admin_bp.route("/payments")
@admin_required
def payments():
    status_filter = request.args.get("status", "pending").strip().lower()
    stmt = PaymentRequest.query
    if status_filter in {"pending", "approved", "rejected"}:
        stmt = stmt.filter_by(status=status_filter)
    requests_list = stmt.order_by(PaymentRequest.created_at.desc()).all()
    return render_template(
        "admin/payments.html",
        payments=requests_list,
        status_filter=status_filter,
    )


@admin_bp.route("/payments/<int:req_id>/screenshot")
@admin_required
def payment_screenshot(req_id: int):
    from flask import Response

    pr = db.session.get(PaymentRequest, req_id)
    if not pr:
        return "Payment request not found", 404
    if pr.screenshot_data:
        return Response(
            bytes(pr.screenshot_data),
            status=200,
            mimetype="image/jpeg",
            headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"},
        )
    if not pr.screenshot_path or pr.screenshot_path == "db":
        return "Screenshot image was not saved for this older payment request.", 404
    return serve_stored_asset(
        prefix="payment_screenshots",
        local_dir_key="PRIVATE_PAYMENTS_DIR",
        relative_path=pr.screenshot_path,
        mime_type="image/jpeg",
        cache_control="private, no-store",
    )


@admin_bp.route("/payments/<int:req_id>/review", methods=["POST"])
@admin_required
def payment_review(req_id: int):
    action = request.form.get("action", "").strip().lower()
    reason = request.form.get("rejection_reason", "").strip()

    pr = db.session.get(PaymentRequest, req_id)
    if not pr:
        flash("Payment request not found.", "error")
        return redirect(url_for("admin.payments"))

    if pr.status != "pending":
        flash("This payment request has already been processed.", "warning")
        return redirect(url_for("admin.payments"))

    purchase = db.session.get(Purchase, pr.purchase_id)
    if not purchase or purchase.project_id != pr.project_id or purchase.user_id != pr.user_id:
        flash("Payment integrity check failed.", "error")
        return redirect(url_for("admin.payments"))

    now = datetime.now(timezone.utc)
    if action == "approve":
        pr.status = "approved"
        pr.reviewed_by_admin_id = g.current_admin.id
        pr.reviewed_at = now
        purchase.status = "approved"
        purchase.approved_at = now
        db.session.commit()
        log_admin_action(
            g.current_admin.id,
            "payment_approved",
            "payment_request",
            pr.id,
            f"user={pr.user_id}, project={pr.project_id}, amount=₹{pr.amount}",
        )
        flash("Payment approved! Project folder unlocked for the user.", "success")
    elif action == "reject":
        pr.status = "rejected"
        pr.rejection_reason = reason[:500]
        pr.reviewed_by_admin_id = g.current_admin.id
        pr.reviewed_at = now
        purchase.status = "rejected"
        db.session.commit()
        log_admin_action(
            g.current_admin.id,
            "payment_rejected",
            "payment_request",
            pr.id,
            f"reason={reason[:200]}",
        )
        flash("Payment request rejected. The project remains locked.", "warning")
    else:
        flash("Invalid review action.", "error")

    return redirect(url_for("admin.payments"))


@admin_bp.route("/payments/reset", methods=["POST"])
@admin_required
def payments_reset():
    """Clear all payment requests and purchase records while keeping projects, QR, and admin intact."""
    confirm_text = request.form.get("confirm_text", "").strip().upper()
    if confirm_text != "RESET":
        flash("Reset canceled. Type RESET exactly to clear payment history and sales counters.", "warning")
        return redirect(url_for("admin.payments"))

    deleted_pr = PaymentRequest.query.delete(synchronize_session=False)
    deleted_pu = Purchase.query.delete(synchronize_session=False)
    db.session.commit()
    log_admin_action(
        g.current_admin.id,
        "payments_reset",
        "payment_request",
        None,
        f"deleted_payment_requests={deleted_pr}, deleted_purchases={deleted_pu}",
    )
    flash(
        f"Payment section and sales dashboard reset! Cleared {deleted_pr} payment request(s) and {deleted_pu} purchase record(s). Your projects and QR settings were kept safe.",
        "success",
    )
    return redirect(url_for("admin.payments"))


# 6. User Management
@admin_bp.route("/users")
@admin_required
def users():
    search = request.args.get("q", "").strip()
    stmt = User.query
    if search:
        pattern = f"%{search}%"
        stmt = stmt.filter((User.name.ilike(pattern)) | (User.email.ilike(pattern)))
    items = stmt.order_by(User.created_at.desc()).all()
    return render_template("admin/users.html", users=items, search=search)


@admin_bp.route("/users/<int:user_id>/toggle-active", methods=["POST"])
@admin_required
def user_toggle_active(user_id: int):
    user = db.session.get(User, user_id)
    if not user:
        flash("User not found.", "error")
        return redirect(url_for("admin.users"))
    user.is_active = not user.is_active
    db.session.commit()
    log_admin_action(
        g.current_admin.id,
        "user_activated" if user.is_active else "user_deactivated",
        "user",
        user.id,
        user.email,
    )
    flash(f"User {user.email} is now {'active' if user.is_active else 'deactivated'}.", "success")
    return redirect(url_for("admin.users"))


# 7. QR Code Settings
@admin_bp.route("/qr-settings", methods=["GET", "POST"])
@admin_required
def qr_settings():
    current_qr = get_setting("upi_qr_filename", "")
    qr_enabled = get_setting("upi_qr_enabled", "0") == "1"

    if request.method == "POST":
        action = request.form.get("action", "upload")
        if action == "upload":
            import base64

            file_obj = request.files.get("qr_image")
            try:
                qr_bytes = compress_qr_bytes(file_obj)
            except ValueError as exc:
                flash(str(exc), "error")
                return redirect(url_for("admin.qr_settings"))

            delete_upi_qr_file(current_qr)
            set_setting("upi_qr_filename", "")
            set_setting("upi_qr_b64", base64.b64encode(qr_bytes).decode("ascii"))
            set_setting("upi_qr_enabled", "1")
            log_admin_action(g.current_admin.id, "upi_qr_updated", "site_setting", "upi_qr_b64")
            flash("QR code image saved permanently inside the database!", "success")
        elif action == "toggle":
            new_val = "0" if qr_enabled else "1"
            set_setting("upi_qr_enabled", new_val)
            log_admin_action(g.current_admin.id, "upi_qr_toggled", "site_setting", "upi_qr_enabled", f"enabled={new_val}")
            flash(f"UPI QR code {'enabled' if new_val == '1' else 'disabled'}.", "info")
        elif action == "save_upi_details":
            import re

            upi_id = request.form.get("upi_id", "").strip()[:120]
            if not upi_id or not re.match(r"^[A-Za-z0-9._-]+@[A-Za-z0-9.-]+$", upi_id):
                flash("Please enter a valid UPI ID (example: yourname@okaxis or name@upi).", "error")
                return redirect(url_for("admin.qr_settings"))
            # Switch cleanly to dynamic QR generated from this UPI ID
            delete_upi_qr_file(current_qr)
            set_setting("upi_qr_filename", "")
            set_setting("upi_qr_b64", "")
            set_setting("upi_qr_url", "")
            set_setting("upi_id", upi_id)
            set_setting("upi_qr_enabled", "1")
            log_admin_action(g.current_admin.id, "upi_id_updated", "site_setting", "upi_id")
            flash("UPI ID saved permanently! Your scannable QR image is now generated automatically.", "success")
        elif action == "remove":
            delete_upi_qr_file(current_qr)
            set_setting("upi_qr_filename", "")
            set_setting("upi_qr_b64", "")
            set_setting("upi_qr_url", "")
            set_setting("upi_id", "")
            set_setting("upi_qr_enabled", "0")
            log_admin_action(g.current_admin.id, "upi_qr_removed", "site_setting", "upi_qr")
            flash("UPI QR code removed.", "warning")
        return redirect(url_for("admin.qr_settings"))

    has_db_qr = bool(get_setting("upi_qr_b64", ""))
    upi_id = get_setting("upi_id", "")
    return render_template(
        "admin/qr_settings.html",
        has_qr=bool(current_qr) or has_db_qr or bool(upi_id),
        qr_enabled=qr_enabled,
        upi_id=upi_id,
        upi_instructions=get_setting("upi_instructions", "Scan the QR code, pay the exact INR amount, and upload a screenshot of the completed payment."),
    )


@admin_bp.route("/qr-settings/preview")
@admin_required
def qr_preview():
    import base64
    from flask import Response, current_app
    from app.services.totp_service import build_upi_qr_png_bytes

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
        png_bytes = build_upi_qr_png_bytes(upi_id, payee_name=current_app.config.get("SITE_NAME", "Electrofuse"))
        return Response(
            png_bytes,
            status=200,
            mimetype="image/png",
            headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"},
        )
    filename = get_setting("upi_qr_filename", "")
    if not filename:
        return "No QR configured", 404
    return serve_stored_asset(
        prefix="qr",
        local_dir_key="PRIVATE_QR_DIR",
        relative_path=filename,
        mime_type="image/png",
        cache_control="private, no-store",
    )


# 8. Website Settings
@admin_bp.route("/settings", methods=["GET", "POST"])
@admin_required
def settings():
    if request.method == "POST":
        set_setting("upi_instructions", request.form.get("upi_instructions", "").strip()[:1000])
        set_setting("extra_allowed_extensions", request.form.get("extra_allowed_extensions", "").strip()[:300])
        set_setting("support_email_override", request.form.get("support_email_override", "").strip()[:200])
        set_setting("support_whatsapp_override", request.form.get("support_whatsapp_override", "").strip()[:40])
        log_admin_action(g.current_admin.id, "site_settings_updated", "site_setting", None)
        flash("Website settings saved.", "success")
        return redirect(url_for("admin.settings"))

    messages = ContactMessage.query.order_by(ContactMessage.created_at.desc()).limit(20).all()
    return render_template(
        "admin/settings.html",
        upi_instructions=get_setting("upi_instructions", ""),
        extra_allowed_extensions=get_setting("extra_allowed_extensions", ""),
        support_email_override=get_setting("support_email_override", ""),
        support_whatsapp_override=get_setting("support_whatsapp_override", ""),
        allowed_extensions=all_allowed_extensions_sorted(),
        contact_messages=messages,
    )


# 9. Audit Logs
@admin_bp.route("/audit-logs")
@admin_required
def audit_logs():
    action_filter = request.args.get("action", "").strip()
    stmt = AuditLog.query
    if action_filter:
        stmt = stmt.filter(AuditLog.action.ilike(f"%{action_filter}%"))
    logs = stmt.order_by(AuditLog.created_at.desc()).limit(200).all()
    return render_template("admin/audit_logs.html", logs=logs, action_filter=action_filter)

