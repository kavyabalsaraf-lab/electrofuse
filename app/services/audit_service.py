"""Audit logging and site-settings helpers."""

from flask import request
from app.extensions import db
from app.models import AuditLog, SiteSetting


def log_admin_action(
    admin_id: int | None,
    action: str,
    entity_type: str,
    entity_id: str | int | None = None,
    details: str = "",
) -> None:
    """Record an administrator action inside the audit_logs table."""
    ip_addr = None
    try:
        ip_addr = (request.remote_addr or "")[:64]
    except RuntimeError:
        ip_addr = None

    entry = AuditLog(
        admin_id=admin_id,
        action=action[:100],
        entity_type=entity_type[:60],
        entity_id=str(entity_id)[:64] if entity_id is not None else None,
        details=details[:2000],
        ip_address=ip_addr,
    )
    db.session.add(entry)
    db.session.commit()


def get_setting(key: str, default: str = "") -> str:
    row = SiteSetting.query.filter_by(setting_key=key).first()
    return row.setting_value if row is not None else default


def set_setting(key: str, value: str) -> None:
    row = SiteSetting.query.filter_by(setting_key=key).first()
    if row is None:
        row = SiteSetting(setting_key=key, setting_value=value)
        db.session.add(row)
    else:
        row.setting_value = value
    db.session.commit()

