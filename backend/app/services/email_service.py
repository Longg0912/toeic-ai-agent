"""SMTP email delivery service for transactional emails (e.g., password reset)."""

from __future__ import annotations

import logging
import os
import smtplib
from email.message import EmailMessage
from pathlib import Path

from dotenv import load_dotenv

logger = logging.getLogger(__name__)

PROJECT_ROOT = Path(__file__).resolve().parents[3]
load_dotenv(PROJECT_ROOT / ".env")


class EmailConfigurationError(RuntimeError):
    """Raised when SMTP settings are missing from environment variables."""


class EmailDeliveryError(RuntimeError):
    """Raised when sending an email via SMTP fails."""


def _get_smtp_config() -> dict[str, object]:
    """Load SMTP settings from environment variables."""
    load_dotenv(PROJECT_ROOT / ".env", override=False)

    host = os.getenv("SMTP_HOST", "").strip()
    port_raw = os.getenv("SMTP_PORT", "587").strip()
    username = os.getenv("SMTP_USERNAME", "").strip()
    password = os.getenv("SMTP_PASSWORD", "").strip()
    from_email = os.getenv("SMTP_FROM_EMAIL", "").strip() or username
    use_tls = os.getenv("SMTP_USE_TLS", "true").strip().lower() not in {
        "0",
        "false",
        "no",
    }

    try:
        port = int(port_raw)
    except ValueError as exc:
        raise EmailConfigurationError("SMTP_PORT phải là số nguyên hợp lệ.") from exc

    if not host or not username or not password:
        raise EmailConfigurationError(
            "Chưa cấu hình SMTP_HOST, SMTP_USERNAME hoặc SMTP_PASSWORD trong tệp .env."
        )

    return {
        "host": host,
        "port": port,
        "username": username,
        "password": password,
        "from_email": from_email,
        "use_tls": use_tls,
    }


def send_password_reset_email(
    *,
    to_email: str,
    reset_code: str,
) -> None:
    """Send a 6-digit password reset verification code to the user's email."""
    config = _get_smtp_config()

    msg = EmailMessage()
    msg["Subject"] = "TOEIC AI Tutor - Mã xác nhận đặt lại mật khẩu"
    msg["From"] = str(config["from_email"])
    msg["To"] = to_email

    msg.set_content(
        "Xin chào,\n\n"
        "Bạn vừa yêu cầu đặt lại mật khẩu cho tài khoản TOEIC AI Tutor.\n"
        f"Mã xác nhận của bạn là: {reset_code}\n\n"
        "Mã có hiệu lực trong 15 phút. Nếu bạn không thực hiện yêu cầu này, "
        "vui lòng bỏ qua email này.\n\n"
        "Trân trọng,\n"
        "TOEIC AI Tutor"
    )

    try:
        with smtplib.SMTP(
            str(config["host"]),
            int(config["port"]),
            timeout=15,
        ) as server:
            server.ehlo()
            if config["use_tls"]:
                server.starttls()
                server.ehlo()
            server.login(str(config["username"]), str(config["password"]))
            server.send_message(msg)
    except Exception as exc:
        logger.error("Failed to send password reset email: %s", type(exc).__name__)
        raise EmailDeliveryError(
            "Không thể gửi email xác nhận. Vui lòng kiểm tra cấu hình SMTP hoặc thử lại sau."
        ) from exc
