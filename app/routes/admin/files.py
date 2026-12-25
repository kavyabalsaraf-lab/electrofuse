"""Admin Visual File Manager routes (folders, multi-file upload, preview/stream)."""

from pathlib import Path
from flask import (
    current_app,
    flash,
    g,
    jsonify,
    redirect,
    render_template,
    request,
    url_for,
)
from app.extensions import db, limiter
from app.models import Project, ProjectFile, ProjectFolder
from app.routes.admin import admin_bp, admin_required
from app.services.audit_service import log_admin_action
from app.services.storage_service import (
    all_allowed_extensions_sorted,
    classify_extension,
    delete_private_project_file,
    format_file_size,
    save_private_project_file,
)
from app.services.streaming_service import render_highlighted_code, stream_file_with_range
from app.utils.security import resolve_safe_path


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


@admin_bp.route("/files")
@admin_bp.route("/files/<int:project_id>")
@admin_required
def file_manager(project_id: int | None = None):
    projects = Project.query.order_by(Project.created_at.desc()).all()
    if project_id is None:
        return render_template("admin/file_manager_select.html", projects=projects)

    project = db.session.get(Project, project_id)
    if not project:
        flash("Project not found.", "error")
        return redirect(url_for("admin.file_manager"))

    folder_id = request.args.get("folder", type=int)
    current_folder = None
    if folder_id:
        current_folder = ProjectFolder.query.filter_by(
            id=folder_id, project_id=project.id
        ).first()
        if not current_folder:
            flash("Folder not found in this project.", "warning")
            return redirect(url_for("admin.file_manager", project_id=project.id))

    subfolders = (
        ProjectFolder.query.filter_by(
            project_id=project.id,
            parent_folder_id=current_folder.id if current_folder else None,
        )
        .order_by(ProjectFolder.folder_name.asc())
        .all()
    )
    files = (
        ProjectFile.query.filter_by(
            project_id=project.id,
            folder_id=current_folder.id if current_folder else None,
            is_active=True,
        )
        .order_by(ProjectFile.created_at.desc())
        .all()
    )
    all_folders = (
        ProjectFolder.query.filter_by(project_id=project.id)
        .order_by(ProjectFolder.folder_name.asc())
        .all()
    )

    return render_template(
        "admin/file_manager.html",
        project=project,
        projects=projects,
        current_folder=current_folder,
        breadcrumbs=_build_breadcrumb(current_folder),
        subfolders=subfolders,
        files=files,
        all_folders=all_folders,
        allowed_extensions=all_allowed_extensions_sorted(),
        format_size=format_file_size,
        classify_ext=classify_extension,
    )


@admin_bp.route("/files/<int:project_id>/folders/create", methods=["POST"])
@admin_required
def folder_create(project_id: int):
    project = db.session.get(Project, project_id)
    if not project:
        flash("Project not found.", "error")
        return redirect(url_for("admin.file_manager"))

    parent_id = request.form.get("parent_folder_id", type=int) or None
    folder_name = request.form.get("folder_name", "").strip()
    is_preview = bool(request.form.get("is_preview"))

    if parent_id and not ProjectFolder.query.filter_by(id=parent_id, project_id=project.id).first():
        flash("Invalid parent folder.", "error")
        return redirect(url_for("admin.file_manager", project_id=project.id))

    if not folder_name or len(folder_name) > 140 or "/" in folder_name or "\\" in folder_name:
        flash("Enter a valid folder name (no slashes, max 140 chars).", "error")
        return redirect(url_for("admin.file_manager", project_id=project.id, folder=parent_id))

    exists = ProjectFolder.query.filter_by(
        project_id=project.id, parent_folder_id=parent_id, folder_name=folder_name
    ).first()
    if exists:
        flash("A folder with that name already exists here.", "warning")
        return redirect(url_for("admin.file_manager", project_id=project.id, folder=parent_id))

    folder = ProjectFolder(
        project_id=project.id,
        parent_folder_id=parent_id,
        folder_name=folder_name,
        is_preview=is_preview,
    )
    db.session.add(folder)
    db.session.commit()
    log_admin_action(
        g.current_admin.id,
        "folder_created",
        "project_folder",
        folder.id,
        f"project={project.id}, name={folder_name}",
    )
    flash(f"Created folder '{folder_name}'.", "success")
    return redirect(url_for("admin.file_manager", project_id=project.id, folder=parent_id))


@admin_bp.route("/files/<int:project_id>/folders/<int:folder_id>/rename", methods=["POST"])
@admin_required
def folder_rename(project_id: int, folder_id: int):
    folder = ProjectFolder.query.filter_by(id=folder_id, project_id=project_id).first()
    if not folder:
        flash("Folder not found.", "error")
        return redirect(url_for("admin.file_manager", project_id=project_id))

    new_name = request.form.get("folder_name", "").strip()
    if not new_name or len(new_name) > 140 or "/" in new_name or "\\" in new_name:
        flash("Invalid folder name.", "error")
    else:
        old = folder.folder_name
        folder.folder_name = new_name
        db.session.commit()
        log_admin_action(g.current_admin.id, "folder_renamed", "project_folder", folder.id, f"{old} -> {new_name}")
        flash(f"Renamed folder to '{new_name}'.", "success")
    return redirect(url_for("admin.file_manager", project_id=project_id, folder=folder.parent_folder_id))


@admin_bp.route("/files/<int:project_id>/folders/<int:folder_id>/delete", methods=["POST"])
@admin_required
def folder_delete(project_id: int, folder_id: int):
    folder = ProjectFolder.query.filter_by(id=folder_id, project_id=project_id).first()
    if not folder:
        flash("Folder not found.", "error")
        return redirect(url_for("admin.file_manager", project_id=project_id))

    parent_id = folder.parent_folder_id
    # Collect files inside folder subtree and remove private files safely
    stack = [folder]
    all_target_folders = []
    while stack:
        curr = stack.pop()
        all_target_folders.append(curr)
        stack.extend(curr.subfolders.all())

    for f in all_target_folders:
        for pf in f.files.all():
            delete_private_project_file(pf.storage_path)
            db.session.delete(pf)

    name = folder.folder_name
    db.session.delete(folder)
    db.session.commit()
    log_admin_action(g.current_admin.id, "folder_deleted", "project_folder", folder_id, f"name={name}")
    flash(f"Deleted folder '{name}' and its contents.", "success")
    return redirect(url_for("admin.file_manager", project_id=project_id, folder=parent_id))


@admin_bp.route("/files/<int:project_id>/upload", methods=["POST"])
@admin_required
@limiter.limit("60 per minute")
def file_upload(project_id: int):
    """Handle single or multi-file upload (supports AJAX progress bar + standard form POST)."""
    is_ajax = request.headers.get("X-Requested-With") == "XMLHttpRequest" or "application/json" in request.headers.get("Accept", "")
    project = db.session.get(Project, project_id)
    if not project:
        if is_ajax:
            return jsonify({"ok": False, "error": "Project not found."}), 404
        flash("Project not found.", "error")
        return redirect(url_for("admin.file_manager"))

    folder_id = request.form.get("folder_id", type=int) or None
    folder = None
    if folder_id:
        folder = ProjectFolder.query.filter_by(id=folder_id, project_id=project.id).first()
        if not folder:
            msg = "Selected folder does not belong to this project."
            if is_ajax:
                return jsonify({"ok": False, "error": msg}), 400
            flash(msg, "error")
            return redirect(url_for("admin.file_manager", project_id=project.id))

    is_preview = bool(request.form.get("is_preview"))
    uploads = request.files.getlist("files")
    if not uploads:
        single = request.files.get("file")
        if single:
            uploads = [single]

    if not uploads or all(not f.filename for f in uploads):
        msg = "Please choose at least one file to upload."
        if is_ajax:
            return jsonify({"ok": False, "error": msg}), 400
        flash(msg, "warning")
        return redirect(url_for("admin.file_manager", project_id=project.id, folder=folder_id))

    saved_items = []
    errors = []
    for storage in uploads:
        if not storage or not storage.filename:
            continue
        try:
            meta = save_private_project_file(
                storage, category_slug=project.category.slug, project_id=project.id
            )
            pf = ProjectFile(
                project_id=project.id,
                folder_id=folder.id if folder else None,
                original_filename=meta["original_filename"],
                storage_filename=meta["storage_filename"],
                storage_path=meta["storage_path"],
                file_extension=meta["file_extension"],
                mime_type=meta["mime_type"],
                file_size=meta["file_size"],
                is_preview=is_preview,
                is_active=True,
            )
            db.session.add(pf)
            db.session.commit()
            log_admin_action(
                g.current_admin.id,
                "file_uploaded",
                "project_file",
                pf.id,
                f"project={project.id}, name={pf.original_filename}, size={pf.file_size}, preview={is_preview}",
            )
            saved_items.append(
                {
                    "id": pf.id,
                    "name": pf.original_filename,
                    "size": format_file_size(pf.file_size),
                    "ext": pf.file_extension,
                    "is_preview": pf.is_preview,
                }
            )
        except ValueError as exc:
            errors.append(f"{storage.filename}: {exc}")

    if is_ajax:
        status = 200 if saved_items and not errors else (207 if saved_items else 400)
        return jsonify({"ok": bool(saved_items), "uploaded": saved_items, "errors": errors}), status

    if saved_items:
        flash(f"Uploaded {len(saved_items)} file(s) securely.", "success")
    for err in errors:
        flash(err, "error")
    return redirect(url_for("admin.file_manager", project_id=project.id, folder=folder_id))


@admin_bp.route("/files/<int:project_id>/item/<int:file_id>/toggle-preview", methods=["POST"])
@admin_required
def file_toggle_preview(project_id: int, file_id: int):
    pf = ProjectFile.query.filter_by(id=file_id, project_id=project_id).first()
    if not pf:
        flash("File not found.", "error")
        return redirect(url_for("admin.file_manager", project_id=project_id))
    pf.is_preview = not pf.is_preview
    db.session.commit()
    log_admin_action(
        g.current_admin.id,
        "file_access_changed",
        "project_file",
        pf.id,
        f"is_preview={pf.is_preview}",
    )
    flash(
        f"'{pf.original_filename}' is now {'Public Preview' if pf.is_preview else 'Locked (Paid)'}.",
        "success",
    )
    return redirect(url_for("admin.file_manager", project_id=project_id, folder=pf.folder_id))


@admin_bp.route("/files/<int:project_id>/item/<int:file_id>/move", methods=["POST"])
@admin_required
def file_move(project_id: int, file_id: int):
    pf = ProjectFile.query.filter_by(id=file_id, project_id=project_id).first()
    if not pf:
        flash("File not found.", "error")
        return redirect(url_for("admin.file_manager", project_id=project_id))
    target_folder_id = request.form.get("target_folder_id", type=int) or None
    if target_folder_id and not ProjectFolder.query.filter_by(id=target_folder_id, project_id=project_id).first():
        flash("Target folder not found.", "error")
    else:
        pf.folder_id = target_folder_id
        db.session.commit()
        log_admin_action(g.current_admin.id, "file_moved", "project_file", pf.id, f"folder={target_folder_id}")
        flash(f"Moved '{pf.original_filename}'.", "success")
    return redirect(url_for("admin.file_manager", project_id=project_id, folder=target_folder_id))


@admin_bp.route("/files/<int:project_id>/item/<int:file_id>/rename", methods=["POST"])
@admin_required
def file_rename(project_id: int, file_id: int):
    pf = ProjectFile.query.filter_by(id=file_id, project_id=project_id).first()
    if not pf:
        flash("File not found.", "error")
        return redirect(url_for("admin.file_manager", project_id=project_id))
    new_name = request.form.get("original_filename", "").strip()
    if not new_name or len(new_name) > 250 or "/" in new_name or "\\" in new_name:
        flash("Invalid filename.", "error")
    else:
        old = pf.original_filename
        pf.original_filename = new_name
        db.session.commit()
        log_admin_action(g.current_admin.id, "file_renamed", "project_file", pf.id, f"{old} -> {new_name}")
        flash(f"Renamed to '{new_name}'.", "success")
    return redirect(url_for("admin.file_manager", project_id=project_id, folder=pf.folder_id))


@admin_bp.route("/files/<int:project_id>/item/<int:file_id>/delete", methods=["POST"])
@admin_required
def file_delete(project_id: int, file_id: int):
    pf = ProjectFile.query.filter_by(id=file_id, project_id=project_id).first()
    if not pf:
        flash("File not found.", "error")
        return redirect(url_for("admin.file_manager", project_id=project_id))

    folder_id = pf.folder_id
    name = pf.original_filename
    delete_private_project_file(pf.storage_path)
    db.session.delete(pf)
    db.session.commit()
    log_admin_action(g.current_admin.id, "file_deleted", "project_file", file_id, f"name={name}")
    flash(f"Deleted '{name}'.", "success")
    return redirect(url_for("admin.file_manager", project_id=project_id, folder=folder_id))


@admin_bp.route("/files/<int:project_id>/item/<int:file_id>/preview")
@admin_required
def file_preview(project_id: int, file_id: int):
    pf = ProjectFile.query.filter_by(id=file_id, project_id=project_id).first()
    if not pf:
        flash("File not found.", "error")
        return redirect(url_for("admin.file_manager", project_id=project_id))

    group = classify_extension(pf.file_extension)
    base_dir = Path(current_app.config["PRIVATE_PROJECTS_DIR"])
    disk_path = resolve_safe_path(base_dir, pf.storage_path)
    code_html = None
    code_css = None
    if group == "code" or pf.file_extension in {"txt", "md", "csv"}:
        if disk_path.is_file():
            code_html, code_css = render_highlighted_code(disk_path, pf.original_filename)

    return render_template(
        "admin/file_preview.html",
        project=pf.project,
        file_obj=pf,
        group=group,
        code_html=code_html,
        code_css=code_css,
        format_size=format_file_size,
    )


@admin_bp.route("/files/<int:project_id>/item/<int:file_id>/stream")
@admin_required
def file_stream(project_id: int, file_id: int):
    pf = ProjectFile.query.filter_by(id=file_id, project_id=project_id).first()
    if not pf:
        return "Not found", 404
    base_dir = Path(current_app.config["PRIVATE_PROJECTS_DIR"])
    try:
        disk_path = resolve_safe_path(base_dir, pf.storage_path)
    except ValueError:
        return "Forbidden", 403
    return stream_file_with_range(disk_path, pf.mime_type, inline_filename=pf.original_filename)

