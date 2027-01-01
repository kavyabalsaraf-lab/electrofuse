"""Electrofuse Flask application factory."""

from pathlib import Path
import os
import click
from flask import Flask, flash, redirect, render_template, session, url_for
from flask_login import current_user, logout_user
from sqlalchemy import event
from sqlalchemy.engine import Engine
from werkzeug.middleware.proxy_fix import ProxyFix
from config import CONFIG_MAP
from app.extensions import csrf, db, limiter, login_manager, migrate, oauth
from app.utils.security import apply_security_headers, safe_slug

DEFAULT_CATEGORIES = [
    ("Arduino Projects", "Microcontroller builds using Uno, Nano, Mega, sensors, and actuators.", "cpu"),
    ("ESP32 Projects", "Wi-Fi and Bluetooth connected builds powered by ESP32 and ESP32-S3.", "wifi"),
    ("STM32 Projects", "High-performance ARM Cortex-M firmware and peripheral engineering.", "chip"),
    ("Embedded Systems", "Bare-metal C/C++, RTOS, low-level drivers, and industrial control.", "layers"),
    ("Robotics", "Autonomous bots, motor drivers, kinematics, LIDAR, and control loops.", "bot"),
    ("Internet of Things", "Cloud telemetry, MQTT pipelines, smart home nodes, and edge sensors.", "cloud"),
    ("VLSI Projects", "Verilog/VHDL designs, FPGA synthesis, RTL verification, and ASIC labs.", "grid"),
    ("PCB Design", "Multi-layer KiCad schematics, layout guidelines, Gerber sets, and BOMs.", "circuit"),
    ("Electronics and Communication", "RF circuits, SDR, DSP, antenna design, and modulation labs.", "radio"),
    ("Artificial Intelligence in Electronics", "TinyML, edge vision, anomaly detection, and embedded neural networks.", "spark"),
]


@event.listens_for(Engine, "connect")
def _configure_sqlite_pragmas(dbapi_connection, _connection_record):
    """Enable SQLite foreign keys and WAL concurrency safely."""
    module_name = dbapi_connection.__class__.__module__
    if "sqlite3" in module_name:
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON;")
        cursor.execute("PRAGMA journal_mode=WAL;")
        cursor.execute("PRAGMA synchronous=NORMAL;")
        cursor.execute("PRAGMA busy_timeout=30000;")
        cursor.close()


def _ensure_directories(app: Flask) -> None:
    for key in (
        "INSTANCE_DIR",
        "PRIVATE_STORAGE_DIR",
        "PRIVATE_PROJECTS_DIR",
        "PRIVATE_PAYMENTS_DIR",
        "PRIVATE_QR_DIR",
        "PUBLIC_UPLOADS_DIR",
    ):
        Path(app.config[key]).mkdir(parents=True, exist_ok=True)
    (Path(app.config["INSTANCE_DIR"]) / "backups").mkdir(parents=True, exist_ok=True)


def create_app(config_name: str = "development") -> Flask:
    cfg_class = CONFIG_MAP.get(config_name, CONFIG_MAP["development"])
    if hasattr(cfg_class, "validate"):
        cfg_class.validate()

    app = Flask(__name__, instance_relative_config=True)
    app.config.from_object(cfg_class)

    # Respect X-Forwarded-* headers behind Render / Nginx HTTPS proxies
    if config_name == "production":
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1, x_prefix=1)

    _ensure_directories(app)

    # Initialize extensions
    db.init_app(app)
    migrate.init_app(app, db)
    csrf.init_app(app)
    login_manager.init_app(app)
    limiter.init_app(app)
    oauth.init_app(app)

    # Import models so SQLAlchemy metadata is fully registered
    from app import models  # noqa: F401
    from app.models import Category, User

    @login_manager.user_loader
    def load_user(user_id: str):
        try:
            user = db.session.get(User, int(user_id))
            return user if (user and user.is_active) else None
        except (ValueError, TypeError):
            return None

    # Register blueprints (customer login/registration removed; Admin Portal remains protected)
    from app.routes import admin_bp, main_bp, projects_bp

    app.register_blueprint(main_bp)
    app.register_blueprint(admin_bp)
    app.register_blueprint(projects_bp)

    # Global template context
    @app.context_processor
    def inject_site_globals():
        from app.services.audit_service import get_setting

        support_email = app.config["SUPPORT_EMAIL"]
        support_whatsapp = app.config["SUPPORT_WHATSAPP_NUMBER"]
        try:
            email_ovr = get_setting("support_email_override", "").strip()
            wa_ovr = get_setting("support_whatsapp_override", "").strip()
            if email_ovr:
                support_email = email_ovr
            if wa_ovr:
                support_whatsapp = wa_ovr
        except Exception:
            pass

        return {
            "site_name": app.config["SITE_NAME"],
            "site_tagline": app.config["SITE_TAGLINE"],
            "site_domain": app.config["SITE_DOMAIN"],
            "support_email": support_email,
            "support_whatsapp": support_whatsapp,
        }

    # Security headers
    is_prod = config_name == "production"

    @app.after_request
    def _set_headers(response):
        return apply_security_headers(response, is_production=is_prod)

    # Custom error pages
    @app.errorhandler(404)
    def not_found(_err):
        return render_template("errors/404.html"), 404

    @app.errorhandler(429)
    def rate_limited(_err):
        return render_template("errors/429.html"), 429

    @app.errorhandler(500)
    def server_error(_err):
        db.session.rollback()
        return render_template("errors/500.html"), 500

    # CLI commands
    _register_cli(app, Category)

    # Optional automatic DB/category/admin bootstrap for platforms without free SSH (e.g., Render Free)
    if os.getenv("AUTO_INIT_DB", "").strip().lower() in {"1", "true", "yes"} and config_name != "testing":
        with app.app_context():
            _bootstrap_database(app, Category)

    return app


def _ensure_project_columns() -> None:
    """Safely add new columns to existing SQLite/PostgreSQL databases without data loss."""
    from sqlalchemy import inspect, text

    inspector = inspect(db.engine)
    dialect = db.engine.dialect.name
    blob_type = "BYTEA" if dialect == "postgresql" else "BLOB"
    tables = set(inspector.get_table_names())
    with db.engine.begin() as conn:
        if "projects" in tables:
            cols = {c["name"] for c in inspector.get_columns("projects")}
            if "resource_link" not in cols:
                conn.execute(
                    text("ALTER TABLE projects ADD COLUMN resource_link VARCHAR(500) NOT NULL DEFAULT ''")
                )
            if "thumbnail_url" not in cols:
                conn.execute(
                    text("ALTER TABLE projects ADD COLUMN thumbnail_url VARCHAR(500) NOT NULL DEFAULT ''")
                )
            if "thumbnail_data" not in cols:
                conn.execute(
                    text(f"ALTER TABLE projects ADD COLUMN thumbnail_data {blob_type}")
                )
        if "payment_requests" in tables:
            pr_cols = {c["name"] for c in inspector.get_columns("payment_requests")}
            if "screenshot_data" not in pr_cols:
                conn.execute(
                    text(f"ALTER TABLE payment_requests ADD COLUMN screenshot_data {blob_type}")
                )


def _bootstrap_database(app: Flask, Category) -> None:
    """Idempotently create missing tables, default categories, and optional initial admin."""
    from app.models import AdminUser
    from app.utils.security import hash_password

    db.create_all()
    _ensure_project_columns()
    for order, (name, description, icon_name) in enumerate(DEFAULT_CATEGORIES, start=1):
        slug = safe_slug(name)
        if not Category.query.filter_by(slug=slug).first():
            db.session.add(
                Category(
                    name=name,
                    slug=slug,
                    description=description,
                    icon_name=icon_name,
                    display_order=order,
                )
            )
    db.session.commit()

    boot_user = os.getenv("ADMIN_BOOTSTRAP_USERNAME", "").strip()
    boot_pass = os.getenv("ADMIN_BOOTSTRAP_PASSWORD", "")
    if boot_user and len(boot_pass) >= 10 and AdminUser.query.count() == 0:
        db.session.add(
            AdminUser(
                username=boot_user,
                password_hash=hash_password(boot_pass),
                two_factor_enabled=False,
                is_active=True,
            )
        )
        db.session.commit()
        app.logger.info("Bootstrapped initial administrator '%s'.", boot_user)


def _register_cli(app: Flask, Category) -> None:
    @app.cli.command("init-db")
    def init_db_command():
        """Create database tables and seed the 10 default project categories."""
        db.create_all()
        added = 0
        for order, (name, description, icon_name) in enumerate(DEFAULT_CATEGORIES, start=1):
            slug = safe_slug(name)
            existing = Category.query.filter_by(slug=slug).first()
            if not existing:
                db.session.add(
                    Category(
                        name=name,
                        slug=slug,
                        description=description,
                        icon_name=icon_name,
                        display_order=order,
                    )
                )
                added += 1
        db.session.commit()
        click.echo(f"Database initialized. Added {added} default categories.")

    @app.cli.command("create-admin")
    @click.option("--username", prompt="Admin username", help="Unique administrator username.")
    @click.option(
        "--password",
        prompt=True,
        hide_input=True,
        confirmation_prompt=True,
        help="Strong password (at least 10 characters).",
    )
    def create_admin_command(username: str, password: str):
        """Provision an administrator account securely from the command line."""
        from app.models import AdminUser
        from app.utils.security import hash_password

        uname = username.strip()
        if len(uname) < 3 or len(uname) > 80:
            raise click.ClickException("Username must be between 3 and 80 characters.")
        if len(password) < 10:
            raise click.ClickException("Admin password must be at least 10 characters long.")

        if AdminUser.query.filter_by(username=uname).first():
            raise click.ClickException(f"Admin user '{uname}' already exists.")

        admin = AdminUser(
            username=uname,
            password_hash=hash_password(password),
            two_factor_enabled=False,
            is_active=True,
        )
        db.session.add(admin)
        db.session.commit()
        click.echo(f"Administrator '{uname}' created. Sign in at /admin/login and enable 2FA.")

