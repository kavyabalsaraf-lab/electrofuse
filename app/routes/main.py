"""Public pages and catalog entry routes for Phase 1."""

from flask import Blueprint, flash, redirect, render_template, request, url_for
from sqlalchemy import func, or_
from app.extensions import db, limiter
from app.models import Category, ContactMessage, Project
from app.services.streaming_service import serve_stored_asset

main_bp = Blueprint("main", __name__)

FAQS = [
    {
        "q": "Can I explore electronics projects before creating an account?",
        "a": "Yes. Visitors can browse categories, search the entire library, read full project descriptions, inspect component lists, watch demonstration videos, and explore the folder structure without logging in.",
    },
    {
        "q": "How does the Electrofuse project folder system work?",
        "a": "Every project opens in a Windows Explorer-style folder browser with a folder tree, breadcrumbs, grid and list views, and file metadata. Public preview files are open right away, while source code, circuit diagrams, PCB designs, simulation files, and full reports stay locked until purchase approval.",
    },
    {
        "q": "How do I pay for a project?",
        "a": "Electrofuse uses INR pricing with a static UPI QR code. Click any project to go straight to checkout, scan the QR code, complete payment in your UPI app, enter your name and email, and upload a screenshot. No login or UTR entry is required.",
    },
    {
        "q": "When will my purchased project folder unlock?",
        "a": "Once you upload your payment screenshot, the request enters Pending status. The administrator manually verifies the transfer in the UPI/bank account and approves your purchase, which immediately unlocks the complete project folder in your dashboard.",
    },
    {
        "q": "Are there free projects available?",
        "a": "Yes. Projects priced at ₹0 skip the QR checkout page entirely. Simply click Unlock Free Project to open all resources immediately—no account required.",
    },
    {
        "q": "Can I download a ZIP of everything directly?",
        "a": "To keep the library organized and access-controlled, resources are viewed inside the browser through authorized endpoints (including a syntax-highlighted code viewer, PDF viewer, and protected video streaming) rather than unrestricted direct download links.",
    },
]


def _category_counts() -> dict[int, int]:
    rows = (
        db.session.query(Project.category_id, func.count(Project.id))
        .filter(Project.is_published.is_(True))
        .group_by(Project.category_id)
        .all()
    )
    return {cat_id: count for cat_id, count in rows}


@main_bp.route("/")
def index():
    categories = Category.query.order_by(Category.display_order, Category.name).all()
    counts = _category_counts()

    featured_projects = (
        Project.query.filter_by(is_published=True, is_featured=True)
        .order_by(Project.created_at.desc())
        .limit(6)
        .all()
    )
    if not featured_projects:
        featured_projects = (
            Project.query.filter_by(is_published=True)
            .order_by(Project.created_at.desc())
            .limit(6)
            .all()
        )
    recent_projects = (
        Project.query.filter_by(is_published=True)
        .order_by(Project.created_at.desc())
        .limit(6)
        .all()
    )
    popular_projects = (
        Project.query.filter_by(is_published=True)
        .order_by(Project.view_count.desc(), Project.created_at.desc())
        .limit(6)
        .all()
    )

    total_projects = Project.query.filter_by(is_published=True).count()
    total_categories = len(categories)

    return render_template(
        "main/index.html",
        categories=categories,
        category_counts=counts,
        featured_projects=featured_projects,
        recent_projects=recent_projects,
        popular_projects=popular_projects,
        total_projects=total_projects,
        total_categories=total_categories,
        faqs=FAQS,
    )


@main_bp.route("/explore")
def explore():
    query_text = request.args.get("q", "").strip()
    category_slug = request.args.get("category", "").strip()
    price_type = request.args.get("price", "").strip().lower()
    sort_by = request.args.get("sort", "latest").strip().lower()
    page = max(request.args.get("page", 1, type=int), 1)

    categories = Category.query.order_by(Category.display_order, Category.name).all()
    selected_category = None

    stmt = Project.query.filter_by(is_published=True)

    if category_slug:
        selected_category = Category.query.filter_by(slug=category_slug).first()
        if selected_category:
            stmt = stmt.filter(Project.category_id == selected_category.id)

    if query_text:
        pattern = f"%{query_text}%"
        stmt = stmt.filter(
            or_(
                Project.title.ilike(pattern),
                Project.short_description.ilike(pattern),
                Project.description.ilike(pattern),
                Project.technology.ilike(pattern),
                Project.microcontroller.ilike(pattern),
                Project.components_list.ilike(pattern),
                Project.keywords.ilike(pattern),
            )
        )

    if price_type == "free":
        stmt = stmt.filter(Project.price == 0)
    elif price_type == "paid":
        stmt = stmt.filter(Project.price > 0)

    sort_map = {
        "latest": Project.created_at.desc(),
        "oldest": Project.created_at.asc(),
        "price_asc": Project.price.asc(),
        "price_desc": Project.price.desc(),
        "popular": Project.view_count.desc(),
    }
    stmt = stmt.order_by(sort_map.get(sort_by, Project.created_at.desc()))

    pagination = stmt.paginate(page=page, per_page=12, error_out=False)

    return render_template(
        "main/explore.html",
        categories=categories,
        selected_category=selected_category,
        projects=pagination.items,
        pagination=pagination,
        query_text=query_text,
        price_type=price_type,
        sort_by=sort_by,
    )


@main_bp.route("/categories")
def categories_page():
    categories = Category.query.order_by(Category.display_order, Category.name).all()
    counts = _category_counts()
    return render_template(
        "main/categories.html",
        categories=categories,
        category_counts=counts,
    )


@main_bp.route("/about")
def about():
    return render_template("main/about.html")


@main_bp.route("/contact", methods=["GET", "POST"])
@limiter.limit("10 per hour", methods=["POST"])
def contact():
    if request.method == "POST":
        name = request.form.get("name", "").strip()
        email = request.form.get("email", "").strip()
        subject = request.form.get("subject", "").strip()
        message = request.form.get("message", "").strip()

        errors = []
        if len(name) < 2 or len(name) > 120:
            errors.append("Please enter your name (2–120 characters).")
        if "@" not in email or "." not in email or len(email) > 255:
            errors.append("Please enter a valid email address.")
        if len(subject) < 3 or len(subject) > 200:
            errors.append("Please enter a subject (3–200 characters).")
        if len(message) < 10 or len(message) > 3000:
            errors.append("Please enter a message (10–3000 characters).")

        if errors:
            for err in errors:
                flash(err, "error")
            return render_template(
                "main/contact.html",
                form_data={"name": name, "email": email, "subject": subject, "message": message},
            ), 400

        entry = ContactMessage(name=name, email=email, subject=subject, message=message)
        db.session.add(entry)
        db.session.commit()
        flash("Thanks for reaching out! Your message has been recorded.", "success")
        return redirect(url_for("main.contact"))

    return render_template("main/contact.html", form_data={})


@main_bp.route("/faq")
def faq():
    return render_template("main/faq.html", faqs=FAQS)


@main_bp.route("/privacy")
def privacy():
    return render_template("main/privacy.html")


@main_bp.route("/terms")
def terms():
    return render_template("main/terms.html")


@main_bp.route("/media/project/<int:project_id>/thumbnail")
def project_thumbnail(project_id: int):
    from flask import Response, abort
    from app.extensions import db

    project = db.session.get(Project, project_id)
    if not project:
        abort(404)
    if project.thumbnail_data:
        return Response(
            bytes(project.thumbnail_data),
            status=200,
            mimetype="image/jpeg",
            headers={"Cache-Control": "public, max-age=604800", "X-Content-Type-Options": "nosniff"},
        )
    if project.thumbnail:
        return serve_stored_asset(
            prefix="thumbnails",
            local_dir_key="PUBLIC_UPLOADS_DIR",
            relative_path=project.thumbnail,
            mime_type="image/jpeg",
            cache_control="public, max-age=604800",
        )
    abort(404)


@main_bp.route("/media/thumbnails/<path:filename>")
def thumbnail_media(filename: str):
    return serve_stored_asset(
        prefix="thumbnails",
        local_dir_key="PUBLIC_UPLOADS_DIR",
        relative_path=filename,
        mime_type="image/jpeg",
        cache_control="public, max-age=604800",
    )


@main_bp.route("/health")
def health():
    return {"status": "ok", "service": "electrofuse"}, 200

