"""Automatic in-app and optional SMTP email notifications."""

import os
import smtplib
from email.message import EmailMessage
from db import get_db, now_iso


def send_email_if_configured(to_email, subject, body):
    host = os.environ.get("SMTP_HOST", "").strip()
    if not host or not to_email or "@" not in to_email:
        return False
    port = int(os.environ.get("SMTP_PORT", "587"))
    username = os.environ.get("SMTP_USER", "").strip()
    password = os.environ.get("SMTP_PASS", "").strip()
    sender = os.environ.get("SMTP_FROM", username or "no-reply@smartassist.local")

    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = sender
    msg["To"] = to_email
    msg.set_content(body)

    try:
        with smtplib.SMTP(host, port, timeout=10) as smtp:
            smtp.starttls()
            if username and password:
                smtp.login(username, password)
            smtp.send_message(msg)
        return True
    except Exception:
        return False


def create_notification(title, body, user_id=None, email=None, kind="info"):
    emailed = 1 if send_email_if_configured(email, title, body) else 0
    with get_db() as conn:
        conn.execute(
            """INSERT INTO notifications (user_id, email, title, body, kind, is_read, email_sent, created_at)
               VALUES (?, ?, ?, ?, ?, 0, ?, ?)""",
            (user_id, email, title, body, kind, emailed, now_iso()),
        )
    return bool(emailed)
