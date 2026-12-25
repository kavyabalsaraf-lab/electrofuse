"""Database model exports so Alembic/Flask-Migrate discovers every table."""

from app.models.user import (
    AdminBackupCode,
    AdminUser,
    EmailToken,
    OAuthIdentity,
    User,
    UserSession,
)
from app.models.catalog import Category, Project, ProjectFile, ProjectFolder
from app.models.commerce import PaymentRequest, Purchase
from app.models.system import AuditLog, ContactMessage, SiteSetting

__all__ = [
    "User",
    "OAuthIdentity",
    "EmailToken",
    "AdminUser",
    "AdminBackupCode",
    "UserSession",
    "Category",
    "Project",
    "ProjectFolder",
    "ProjectFile",
    "Purchase",
    "PaymentRequest",
    "SiteSetting",
    "AuditLog",
    "ContactMessage",
]

