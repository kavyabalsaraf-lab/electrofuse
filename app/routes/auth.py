"""User authentication blueprint: Email auth + Google OAuth 2.0."""

from flask import (
    Blueprint,
    current_app,
    flash,
    redirect,
    render_template,
    request,
    session,
    url_for,
)
from flask_login import current_user, login_required, login_user, logout_user
from app.extensions import db, limiter, oauth
from app.forms.auth_forms import (
    ForgotPasswordForm,
    LoginForm,
    RegisterForm,
    ResetPasswordForm,
)
from app.models import User, UserSession
from app.services.auth_service import (
    consume_email_token,
    is_google_oauth_configured,
    is_safe_redirect_url,
    link_or_create_google_user,
    revoke_current_session,
    send_password_reset_email,
    send_verification_email,
    start_user_session,
)
from app.utils.security import hash_password, password_needs_rehash, verify_password

auth_bp = Blueprint("auth", __name__, url_prefix="/auth")


def _safe_next_target() -> str:
    candidate = request.args.get("next") or request.form.get("next") or session.pop("auth_next", None)
    if candidate and is_safe_redirect_url(candidate):
        return candidate
    return url_for("main.index")


@auth_bp.route("/register", methods=["GET", "POST"])
@limiter.limit("10 per hour", methods=["POST"])
def register():
    if current_user.is_authenticated:
        return redirect(url_for("main.index"))

    form = RegisterForm()
    next_url = request.args.get("next", "")
    if next_url and is_safe_redirect_url(next_url):
        session["auth_next"] = next_url

    if form.validate_on_submit():
        email = form.email.data.strip().lower()
        name = form.name.data.strip()

        existing = User.query.filter_by(email=email).first()
        if existing:
            flash(
                "An account with this email already exists. Please sign in or reset your password.",
                "warning",
            )
            return render_template(
                "auth/register.html",
                form=form,
                google_enabled=is_google_oauth_configured(),
            ), 409

        user = User(
            name=name,
            email=email,
            password_hash=hash_password(form.password.data),
            email_verified=False,
            is_active=True,
        )
        db.session.add(user)
        db.session.commit()

        send_verification_email(user)
        session.pop("ef_session_token", None)
        login_user(user)
        start_user_session(user)

        flash(
            "Account created! Please check your email (or server console in local dev) to verify your address.",
            "success",
        )
        return redirect(_safe_next_target())

    return render_template(
        "auth/register.html",
        form=form,
        google_enabled=is_google_oauth_configured(),
    )


@auth_bp.route("/login", methods=["GET", "POST"])
@limiter.limit("10 per minute", methods=["POST"])
def login():
    if current_user.is_authenticated:
        return redirect(url_for("main.index"))

    form = LoginForm()
    next_url = request.args.get("next", "")
    if next_url and is_safe_redirect_url(next_url):
        session["auth_next"] = next_url

    if form.validate_on_submit():
        email = form.email.data.strip().lower()
        user = User.query.filter_by(email=email).first()

        if not user or not user.password_hash or not verify_password(user.password_hash, form.password.data):
            flash("Invalid email address or password.", "error")
            return render_template(
                "auth/login.html",
                form=form,
                google_enabled=is_google_oauth_configured(),
            ), 401

        if not user.is_active:
            flash("This account has been deactivated. Please contact support.", "error")
            return render_template(
                "auth/login.html",
                form=form,
                google_enabled=is_google_oauth_configured(),
            ), 403

        if password_needs_rehash(user.password_hash):
            user.password_hash = hash_password(form.password.data)
            db.session.commit()

        # Rotate session cleanly on login
        revoke_current_session()
        login_user(user, remember=bool(form.remember.data))
        start_user_session(user)

        flash(f"Welcome back, {user.name}!", "success")
        return redirect(_safe_next_target())

    return render_template(
        "auth/login.html",
        form=form,
        google_enabled=is_google_oauth_configured(),
    )


@auth_bp.route("/logout", methods=["POST"])
@login_required
def logout():
    revoke_current_session()
    logout_user()
    session.pop("auth_next", None)
    flash("You have been signed out securely.", "info")
    return redirect(url_for("main.index"))


@auth_bp.route("/verify-email/<token>")
def verify_email(token: str):
    user = consume_email_token(token, purpose="verify_email")
    if not user:
        flash("This verification link is invalid or has expired.", "error")
        return redirect(url_for("main.index"))

    if not user.email_verified:
        user.email_verified = True
        db.session.commit()

    flash("Your email address has been verified!", "success")
    return redirect(url_for("main.index"))


@auth_bp.route("/resend-verification", methods=["POST"])
@login_required
@limiter.limit("5 per hour")
def resend_verification():
    if current_user.email_verified:
        flash("Your email address is already verified.", "info")
    else:
        send_verification_email(current_user)
        flash("A new verification link has been sent (check console in local dev).", "success")
    return redirect(request.referrer if is_safe_redirect_url(request.referrer) else url_for("main.index"))


@auth_bp.route("/forgot-password", methods=["GET", "POST"])
@limiter.limit("5 per hour", methods=["POST"])
def forgot_password():
    if current_user.is_authenticated:
        return redirect(url_for("main.index"))

    form = ForgotPasswordForm()
    if form.validate_on_submit():
        email = form.email.data.strip().lower()
        user = User.query.filter_by(email=email, is_active=True).first()
        if user:
            send_password_reset_email(user)
        # Always show the same message so attackers cannot enumerate accounts
        flash(
            "If an account exists for that email, a password reset link has been sent.",
            "info",
        )
        return redirect(url_for("auth.login"))

    return render_template("auth/forgot_password.html", form=form)


@auth_bp.route("/reset-password/<token>", methods=["GET", "POST"])
@limiter.limit("10 per hour", methods=["POST"])
def reset_password(token: str):
    form = ResetPasswordForm()
    if form.validate_on_submit():
        user = consume_email_token(token, purpose="reset_password")
        if not user:
            flash("This password reset link is invalid or has expired.", "error")
            return redirect(url_for("auth.forgot_password"))

        user.password_hash = hash_password(form.password.data)
        # Revoke all active sessions after a password reset for security
        UserSession.query.filter_by(user_id=user.id, is_revoked=False).update(
            {"is_revoked": True}
        )
        db.session.commit()

        flash("Your password has been updated. Please sign in with your new password.", "success")
        return redirect(url_for("auth.login"))

    return render_template("auth/reset_password.html", form=form, token=token)


@auth_bp.route("/google/login")
@limiter.limit("15 per minute")
def google_login():
    if not is_google_oauth_configured():
        flash(
            "Google OAuth is not configured yet. Add GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET to your .env file.",
            "warning",
        )
        return redirect(url_for("auth.login"))

    next_url = request.args.get("next", "")
    if next_url and is_safe_redirect_url(next_url):
        session["auth_next"] = next_url

    redirect_uri = current_app.config.get("GOOGLE_REDIRECT_URI") or url_for(
        "auth.google_callback", _external=True
    )
    return oauth.google.authorize_redirect(redirect_uri)


@auth_bp.route("/google/callback")
def google_callback():
    if not is_google_oauth_configured():
        flash("Google OAuth is not configured.", "warning")
        return redirect(url_for("auth.login"))

    try:
        token = oauth.google.authorize_access_token()
        userinfo = token.get("userinfo")
        if not userinfo:
            userinfo = oauth.google.userinfo()
    except Exception:
        current_app.logger.warning("Google OAuth callback validation failed", exc_info=True)
        flash("Google sign-in could not be verified. Please try again.", "error")
        return redirect(url_for("auth.login"))

    google_sub = userinfo.get("sub")
    email = userinfo.get("email")
    name = userinfo.get("name") or ""
    email_verified = bool(userinfo.get("email_verified", False))

    if not google_sub or not email:
        flash("Google did not return the required account details.", "error")
        return redirect(url_for("auth.login"))

    try:
        user = link_or_create_google_user(
            google_sub=google_sub,
            email=email,
            name=name,
            email_verified=email_verified,
        )
    except ValueError as exc:
        flash(str(exc), "error")
        return redirect(url_for("auth.login"))

    if not user.is_active:
        flash("This account has been deactivated. Please contact support.", "error")
        return redirect(url_for("auth.login"))

    revoke_current_session()
    login_user(user)
    start_user_session(user)

    flash(f"Signed in with Google as {user.name}.", "success")
    return redirect(_safe_next_target())

