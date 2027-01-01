"""Catalog models: categories, projects, folders, and files."""

from datetime import datetime, timezone
from app.extensions import db


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Category(db.Model):
    __tablename__ = "categories"

    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(120), unique=True, nullable=False)
    slug = db.Column(db.String(140), unique=True, nullable=False, index=True)
    description = db.Column(db.Text, default="", nullable=False)
    icon_name = db.Column(db.String(40), default="chip", nullable=False)
    image = db.Column(db.String(255), nullable=True)
    display_order = db.Column(db.Integer, default=0, nullable=False)
    created_at = db.Column(db.DateTime(timezone=True), default=utcnow, nullable=False)

    projects = db.relationship("Project", back_populates="category", lazy="dynamic")

    def __repr__(self) -> str:
        return f"<Category {self.name}>"


class Project(db.Model):
    __tablename__ = "projects"

    id = db.Column(db.Integer, primary_key=True)
    title = db.Column(db.String(180), nullable=False, index=True)
    slug = db.Column(db.String(200), unique=True, nullable=False, index=True)
    short_description = db.Column(db.String(320), default="", nullable=False)
    description = db.Column(db.Text, default="", nullable=False)
    objective = db.Column(db.Text, default="", nullable=False)
    working_principle = db.Column(db.Text, default="", nullable=False)
    components_list = db.Column(db.Text, default="", nullable=False)
    technology = db.Column(db.String(180), default="", nullable=False, index=True)
    microcontroller = db.Column(db.String(120), default="", nullable=False, index=True)
    keywords = db.Column(db.String(500), default="", nullable=False)
    youtube_url = db.Column(db.String(500), default="", nullable=False)
    # Protected Google Drive / external link revealed ONLY after unlock or payment approval
    resource_link = db.Column(db.String(500), default="", nullable=False)
    thumbnail = db.Column(db.String(255), nullable=True)
    # Permanent thumbnail storage in PostgreSQL/SQLite so Render Free never wipes card images
    thumbnail_url = db.Column(db.String(500), default="", nullable=False)
    thumbnail_data = db.Column(db.LargeBinary, nullable=True)

    category_id = db.Column(
        db.Integer, db.ForeignKey("categories.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    # Stored as integer rupees/paise via Numeric(10, 2) for exact INR arithmetic
    price = db.Column(db.Numeric(10, 2), default=0, nullable=False, index=True)
    is_published = db.Column(db.Boolean, default=False, nullable=False, index=True)
    is_featured = db.Column(db.Boolean, default=False, nullable=False, index=True)
    view_count = db.Column(db.Integer, default=0, nullable=False)

    created_at = db.Column(db.DateTime(timezone=True), default=utcnow, nullable=False, index=True)
    updated_at = db.Column(
        db.DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False
    )

    category = db.relationship("Category", back_populates="projects")
    folders = db.relationship(
        "ProjectFolder", back_populates="project", cascade="all, delete-orphan"
    )
    files = db.relationship(
        "ProjectFile", back_populates="project", cascade="all, delete-orphan"
    )
    purchases = db.relationship("Purchase", back_populates="project", lazy="dynamic")

    @property
    def is_free(self) -> bool:
        return (self.price or 0) == 0

    def __repr__(self) -> str:
        return f"<Project {self.slug}>"


class ProjectFolder(db.Model):
    __tablename__ = "project_folders"
    __table_args__ = (
        db.UniqueConstraint(
            "project_id", "parent_folder_id", "folder_name", name="uq_folder_sibling_name"
        ),
    )

    id = db.Column(db.Integer, primary_key=True)
    project_id = db.Column(
        db.Integer, db.ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True
    )
    parent_folder_id = db.Column(
        db.Integer,
        db.ForeignKey("project_folders.id", ondelete="CASCADE"),
        nullable=True,
        index=True,
    )
    folder_name = db.Column(db.String(140), nullable=False)
    is_preview = db.Column(db.Boolean, default=False, nullable=False)
    created_at = db.Column(db.DateTime(timezone=True), default=utcnow, nullable=False)

    project = db.relationship("Project", back_populates="folders")
    parent = db.relationship(
        "ProjectFolder", remote_side=[id], backref=db.backref("subfolders", lazy="dynamic")
    )
    files = db.relationship("ProjectFile", back_populates="folder", lazy="dynamic")


class ProjectFile(db.Model):
    __tablename__ = "project_files"

    id = db.Column(db.Integer, primary_key=True)
    project_id = db.Column(
        db.Integer, db.ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True
    )
    folder_id = db.Column(
        db.Integer,
        db.ForeignKey("project_folders.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    original_filename = db.Column(db.String(255), nullable=False)
    storage_filename = db.Column(db.String(128), unique=True, nullable=False)
    storage_path = db.Column(db.String(500), nullable=False)
    file_extension = db.Column(db.String(20), nullable=False, index=True)
    mime_type = db.Column(db.String(120), nullable=False)
    file_size = db.Column(db.BigInteger, nullable=False, default=0)
    is_preview = db.Column(db.Boolean, default=False, nullable=False, index=True)
    is_active = db.Column(db.Boolean, default=True, nullable=False, index=True)
    created_at = db.Column(db.DateTime(timezone=True), default=utcnow, nullable=False)

    project = db.relationship("Project", back_populates="files")
    folder = db.relationship("ProjectFolder", back_populates="files")

