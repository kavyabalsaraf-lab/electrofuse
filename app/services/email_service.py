"""Email delivery helper (SMTP in production, console/log output in local dev)."""

import smtplib
from email.message import EmailMessage
from flask import current_app


def send_email(to_email: str, subject: str, body_text: str) -> bool:
    """Send an email via SMTP when configured; otherwise log it for local development."""
    mail_server = current_app.config.get("MAIL_SERVER", "").strip()
    sender = current_app.config.get("MAIL_DEFAULT_SENDER", "").strip() or current_app.config.get(
        "MAIL_USERNAME", ""
    ).strip()

    if not mail_server or not sender:
        current_app.logger.info(
            "\n--- [Electrofuse Dev Email] ---\nTo: %s\nSubject: %s\n\n%s\n-------------------------------",
            to_email,
            subject,
            body_text,
        )
        return True

    msg = EmailMessage()
    msg["From"] = sender
    msg["To"] = to_email
    msg["Subject"] = subject
    msg.set_content(body_text)

    port = int(current_app.config.get("MAIL_PORT", 587))
    use_tls = bool(current_app.config.get("MAIL_USE_TLS", True))
    username = current_app.config.get("MAIL_USERNAME", "").strip()
    password = current_app.config.get("MAIL_PASSWORD", "")

    try:
        with smtplib.SMTP(mail_server, port, timeout=15) as smtp:
            if use_tls:
                smtp.starttls()
            if username and password:
                smtp.login(username, password)
            smtp.send_message(msg)
        return True
    except Exception:
        current_app.logger.exception("Failed to send email to %s", to_email)
        return False

