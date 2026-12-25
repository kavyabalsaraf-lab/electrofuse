"""Admin Portal blueprint package (isolated from customer auth sessions)."""

from functools import wraps
from flask import Blueprint, flash, g, redirect, session, url_for
from app.extensions import db
from app.models import AdminUser

admin_bp = Blueprint("admin", __name__, url_prefix="/admin")


def get_current_admin() -> AdminUser | None:
    admin_id = session.get("ef_admin_id")
    if not admin_id:
        return None
    admin = db.session.get(AdminUser, int(admin_id))
    if not admin or not admin.is_active:
        session.pop("ef_admin_id", None)
        return None
    return admin


def admin_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        admin = get_current_admin()
        if not admin:
            flash("Please sign in to the Admin Portal.", "info")
            return redirect(url_for("admin.login"))
        g.current_admin = admin
        return view(*args, **kwargs)

    return wrapped


@admin_bp.context_processor
def inject_admin_globals():
    return {"current_admin": get_current_admin()}


# Register sub-module routes on admin_bp
from app.routes.admin import auth, core, files, upload  # noqa: E402, F401

