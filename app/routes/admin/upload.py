"""All-in-One Project Uploader route: create a project + upload all resource folders in one step."""

from decimal import Decimal
from flask import flash, g, redirect, render_template, request, url_for
from app.extensions import db, limiter
from app.models import Category, Project, ProjectFile, ProjectFolder
from app.routes.admin import admin_bp, admin_required
from app.routes.admin.core import _delete_public_thumbnail, _parse_inr_price, _unique_project_slug
from app.services.audit_service import log_admin_action
from app.services.storage_service import compress_thumbnail_bytes, save_private_project_file

# (form_field_name, folder_display_name, is_public_preview)
UPLOAD_BUCKETS = [
    ("sample_images", "Sample Images", True),
    ("source_code", "Source Code", False),
    ("circuit_diagrams", "Circuit Diagrams", False),
    ("pcb_designs", "PCB Design", False),
    ("simulation_files", "Simulation Files", False),
    ("project_reports", "Project Report", False),
]


def _clean_external_url(raw: str) -> str:
    url = (raw or "").strip()
    if not url:
        return ""
    if not (url.startswith("https://") or url.startswith("http://")):
        raise ValueError("External link must start with https:// or http://")
    return url[:500]


@admin_bp.route("/upload", methods=["GET", "POST"])
@admin_required
@limiter.limit("30 per hour", methods=["POST"])
def upload_project():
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
            price = Decimal("0.00")
            errors.append(str(exc))

        try:
            resource_link = _clean_external_url(request.form.get("resource_link", ""))
        except ValueError as exc:
            resource_link = ""
            errors.append(f"Google Drive / Resource Link: {exc}")

        try:
            youtube_url = _clean_external_url(request.form.get("youtube_url", ""))
        except ValueError as exc:
            youtube_url = ""
            errors.append(f"YouTube URL: {exc}")

        try:
            thumbnail_url = _clean_external_url(request.form.get("thumbnail_url", ""))
        except ValueError as exc:
            thumbnail_url = ""
            errors.append(f"Thumbnail URL: {exc}")

        thumbnail_data = None
        thumb_file = request.files.get("thumbnail")
        if thumb_file and thumb_file.filename:
            try:
                thumbnail_data = compress_thumbnail_bytes(thumb_file)
            except ValueError as exc:
                errors.append(f"Thumbnail: {exc}")

        if errors:
            for err in errors:
                flash(err, "error")
            return render_template("admin/upload_project.html", categories=categories), 400

        project = Project(
            title=title,
            slug=_unique_project_slug(title),
            short_description=request.form.get("short_description", "").strip()[:320],
            description=request.form.get("description", "").strip(),
            objective=request.form.get("objective", "").strip(),
            working_principle=request.form.get("working_principle", "").strip(),
            components_list=request.form.get("components_list", "").strip(),
            technology=request.form.get("technology", "").strip()[:180],
            microcontroller=request.form.get("microcontroller", "").strip()[:120],
            keywords=request.form.get("keywords", "").strip()[:500],
            youtube_url=youtube_url,
            resource_link=resource_link,
            thumbnail=None,
            thumbnail_url=thumbnail_url,
            thumbnail_data=thumbnail_data,
            category_id=category.id,
            price=price,
            is_published=bool(request.form.get("is_published")),
            is_featured=bool(request.form.get("is_featured")),
        )
        db.session.add(project)
        db.session.flush()

        total_uploaded = 0
        upload_warnings = []

        for field_name, folder_name, is_preview in UPLOAD_BUCKETS:
            folder = ProjectFolder(
                project_id=project.id,
                parent_folder_id=None,
                folder_name=folder_name,
                is_preview=is_preview,
            )
            db.session.add(folder)
            db.session.flush()

            for file_obj in request.files.getlist(field_name):
                if not file_obj or not file_obj.filename:
                    continue
                try:
                    meta = save_private_project_file(
                        file_obj, category_slug=category.slug, project_id=project.id
                    )
                    db.session.add(
                        ProjectFile(
                            project_id=project.id,
                            folder_id=folder.id,
                            original_filename=meta["original_filename"],
                            storage_filename=meta["storage_filename"],
                            storage_path=meta["storage_path"],
                            file_extension=meta["file_extension"],
                            mime_type=meta["mime_type"],
                            file_size=meta["file_size"],
                            is_preview=is_preview,
                            is_active=True,
                        )
                    )
                    total_uploaded += 1
                except ValueError as exc:
                    upload_warnings.append(f"{folder_name} ({file_obj.filename}): {exc}")

        db.session.commit()
        log_admin_action(
            g.current_admin.id,
            "project_uploaded_all_in_one",
            "project",
            project.id,
            f"title={project.title}, files={total_uploaded}, warnings={len(upload_warnings)}",
        )

        flash(
            f"Project '{project.title}' created with {total_uploaded} uploaded file(s) inside organized folders!",
            "success",
        )
        for warning in upload_warnings:
            flash(warning, "warning")

        return redirect(url_for("admin.file_manager", project_id=project.id))

    return render_template("admin/upload_project.html", categories=categories)
