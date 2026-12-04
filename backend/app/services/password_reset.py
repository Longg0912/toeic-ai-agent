"""Password reset business logic with persistent 6-digit verification codes."""

from __future__ import annotations

import hmac
import secrets
import time

from sqlalchemy import text
from sqlalchemy.orm import Session

from backend.app.security.password import hash_password
from backend.app.services.registration import find_user_by_email

RESET_CODE_TTL_SECONDS = 15 * 60  # 15 minutes


class InvalidResetCodeError(Exception):
    """Raised when a password reset code is invalid or expired."""


def _ensure_reset_table(session: Session) -> None:
    """Create the password_reset_codes table if it does not already exist."""
    session.execute(
        text(
            """
            CREATE TABLE IF NOT EXISTS password_reset_codes (
                email TEXT PRIMARY KEY,
                code TEXT NOT NULL,
                expires_at REAL NOT NULL
            )
            """
        )
    )


def clear_reset_codes(session: Session | None = None) -> None:
    """Clear all pending reset codes (helper for tests)."""
    if session is None:
        return
    _ensure_reset_table(session)
    session.execute(text("DELETE FROM password_reset_codes"))
    session.commit()


def create_password_reset_code(
    session: Session,
    *,
    email: str,
    now: float | None = None,
) -> str | None:
    """Create and persist a 6-digit reset code for an active user.

    Returns the 6-digit code if the account exists and is active,
    otherwise returns None without revealing account existence.
    """
    normalized_email = email.strip().lower()
    user = find_user_by_email(session, normalized_email)

    if user is None or not user.is_active:
        return None

    _ensure_reset_table(session)
    code = f"{secrets.randbelow(1_000_000):06d}"
    current_time = time.time() if now is None else now
    expires_at = current_time + RESET_CODE_TTL_SECONDS

    session.execute(
        text(
            """
            INSERT INTO password_reset_codes (email, code, expires_at)
            VALUES (:email, :code, :expires_at)
            ON CONFLICT(email) DO UPDATE SET
                code = excluded.code,
                expires_at = excluded.expires_at
            """
        ),
        {
            "email": normalized_email,
            "code": code,
            "expires_at": expires_at,
        },
    )
    session.commit()
    return code


def reset_user_password(
    session: Session,
    *,
    email: str,
    reset_code: str,
    new_password: str,
    now: float | None = None,
) -> None:
    """Verify the reset code from DB and update the user's Argon2id password hash."""
    normalized_email = email.strip().lower()
    _ensure_reset_table(session)

    row = session.execute(
        text(
            """
            SELECT code, expires_at
            FROM password_reset_codes
            WHERE email = :email
            """
        ),
        {"email": normalized_email},
    ).fetchone()

    current_time = time.time() if now is None else now

    if row is None or current_time >= float(row[1]):
        session.execute(
            text("DELETE FROM password_reset_codes WHERE email = :email"),
            {"email": normalized_email},
        )
        session.commit()
        raise InvalidResetCodeError("Mã xác nhận không hợp lệ hoặc đã hết hạn.")

    stored_code = str(row[0]).strip()
    if not hmac.compare_digest(stored_code, reset_code.strip()):
        raise InvalidResetCodeError("Mã xác nhận không hợp lệ hoặc đã hết hạn.")

    user = find_user_by_email(session, normalized_email)
    if user is None or not user.is_active:
        session.execute(
            text("DELETE FROM password_reset_codes WHERE email = :email"),
            {"email": normalized_email},
        )
        session.commit()
        raise InvalidResetCodeError("Tài khoản không hợp lệ.")

    user.password_hash = hash_password(new_password)
    session.execute(
        text("DELETE FROM password_reset_codes WHERE email = :email"),
        {"email": normalized_email},
    )

    try:
        session.commit()
    except Exception:
        session.rollback()
        raise
