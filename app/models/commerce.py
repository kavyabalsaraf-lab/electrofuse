"""Purchase and manual UPI payment verification models."""

from datetime import datetime, timezone
from app.extensions import db


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Purchase(db.Model):
    __tablename__ = "purchases"
    __table_args__ = (
        db.UniqueConstraint("user_id", "project_id", name="uq_user_project_purchase"),
    )

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(
        db.Integer, db.ForeignKey("users.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    project_id = db.Column(
        db.Integer,
        db.ForeignKey("projects.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    amount = db.Column(db.Numeric(10, 2), nullable=False)
    # pending | approved | rejected
    status = db.Column(db.String(20), default="pending", nullable=False, index=True)
    created_at = db.Column(db.DateTime(timezone=True), default=utcnow, nullable=False)
    approved_at = db.Column(db.DateTime(timezone=True), nullable=True)

    user = db.relationship("User", back_populates="purchases")
    project = db.relationship("Project", back_populates="purchases")
    payment_requests = db.relationship(
        "PaymentRequest", back_populates="purchase", lazy="dynamic"
    )


class PaymentRequest(db.Model):
    __tablename__ = "payment_requests"

    id = db.Column(db.Integer, primary_key=True)
    purchase_id = db.Column(
        db.Integer,
        db.ForeignKey("purchases.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    user_id = db.Column(
        db.Integer, db.ForeignKey("users.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    project_id = db.Column(
        db.Integer,
        db.ForeignKey("projects.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    amount = db.Column(db.Numeric(10, 2), nullable=False)
    screenshot_path = db.Column(db.String(500), nullable=False)
    # Permanent screenshot bytes in PostgreSQL/SQLite so payment proofs survive Render restarts
    screenshot_data = db.Column(db.LargeBinary, nullable=True)
    # pending | approved | rejected
    status = db.Column(db.String(20), default="pending", nullable=False, index=True)
    rejection_reason = db.Column(db.Text, nullable=True)
    reviewed_by_admin_id = db.Column(
        db.Integer, db.ForeignKey("admin_users.id", ondelete="SET NULL"), nullable=True
    )
    reviewed_at = db.Column(db.DateTime(timezone=True), nullable=True)
    created_at = db.Column(db.DateTime(timezone=True), default=utcnow, nullable=False)

    purchase = db.relationship("Purchase", back_populates="payment_requests")
    user = db.relationship("User", back_populates="payment_requests")
    project = db.relationship("Project")

