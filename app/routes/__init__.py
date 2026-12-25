"""Blueprint package exports."""

from app.routes.admin import admin_bp
from app.routes.auth import auth_bp
from app.routes.main import main_bp
from app.routes.projects import projects_bp

__all__ = ["main_bp", "auth_bp", "admin_bp", "projects_bp"]
