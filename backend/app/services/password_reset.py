"""Password reset business logic with hashed 6-digit OTP and brute-force lockout."""

from __future__ import annotations

import hashlib
import hmac
import os
import secrets
import time

from sqlalchemy import text
from sqlalchemy.orm import Session

from backend.app.security.password import hash_password
from backend.app.services.registration import find_user_by_email

RESET_CODE_TTL_SECONDS = 15 * 60  # 15 minutes
MAX_RESET_VERIFY_ATTEMPTS = 5


class InvalidResetCodeError(Exception):
    """Raised when a password reset code is invalid, expired, or locked out."""


def _otp_hmac_key() -> bytes:
    secret = os.getenv("JWT_SECRET_KEY", "").strip()
    if not secret:
        secret = "toeic-ai-tutor-local-otp-hmac-key"
    return secret.encode("utf-8")


def hash_reset_code(email: str, reset_code: str) -> str:
    """Compute a domain-separated HMAC-SHA256 digest of the 6-digit OTP."""
    message = f"password-reset:{email.strip().lower()}:{reset_code.strip()}".encode("utf-8")
    return hmac.new(_otp_hmac_key(), message, hashlib.sha256).hexdigest()


def _ensure_reset_table(session: Session) -> None:
    """Create or migrate password_reset_codes table with hash & attempt tracking."""
    session.execute(
        text(
            """
            CREATE TABLE IF NOT EXISTS password_reset_codes (
                email TEXT PRIMARY KEY,
                code_hash TEXT NOT NULL,
                expires_at REAL NOT NULL,
                failed_attempts INTEGER NOT NULL DEFAULT 0
            )
            """
        )
    )
    cols_rows = session.execute(text("PRAGMA table_info(password_reset_codes)")).fetchall()
    existing_cols = {str(row[1]) for row in cols_rows}

    if "code_hash" not in existing_cols:
        # Seamless upgrade from older plaintext table schema: recreate cleanly
        session.execute(text("DROP TABLE password_reset_codes"))
        session.execute(
            text(
                """
                CREATE TABLE password_reset_codes (
                    email TEXT PRIMARY KEY,
                    code_hash TEXT NOT NULL,
                    expires_at REAL NOT NULL,
                    failed_attempts INTEGER NOT NULL DEFAULT 0
                )
                """
            )
        )
    elif "failed_attempts" not in existing_cols:
        session.execute(
            text(
                "ALTER TABLE password_reset_codes "
                "ADD COLUMN failed_attempts INTEGER NOT NULL DEFAULT 0"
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
    """Create and persist a hashed 6-digit reset code for an active user.

    Returns the plaintext 6-digit code only to the email delivery layer;
    only the HMAC-SHA256 digest is stored in SQLite.
    """
    normalized_email = email.strip().lower()
    user = find_user_by_email(session, normalized_email)

    if user is None or not user.is_active:
        return None

    _ensure_reset_table(session)
    code = f"{secrets.randbelow(1_000_000):06d}"
    code_digest = hash_reset_code(normalized_email, code)
    current_time = time.time() if now is None else now
    expires_at = current_time + RESET_CODE_TTL_SECONDS

    session.execute(
        text(
            """
            INSERT INTO password_reset_codes (email, code_hash, expires_at, failed_attempts)
            VALUES (:email, :code_hash, :expires_at, 0)
            ON CONFLICT(email) DO UPDATE SET
                code_hash = excluded.code_hash,
                expires_at = excluded.expires_at,
                failed_attempts = 0
            """
        ),
        {
            "email": normalized_email,
            "code_hash": code_digest,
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
    """Verify the hashed reset code (max 5 attempts) and update Argon2id password hash."""
    normalized_email = email.strip().lower()
    _ensure_reset_table(session)

    row = session.execute(
        text(
            """
            SELECT code_hash, expires_at, failed_attempts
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

    stored_hash = str(row[0]).strip()
    failed_attempts = int(row[2] or 0)
    candidate_hash = hash_reset_code(normalized_email, reset_code)

    if not hmac.compare_digest(stored_hash, candidate_hash):
        next_attempts = failed_attempts + 1
        if next_attempts >= MAX_RESET_VERIFY_ATTEMPTS:
            session.execute(
                text("DELETE FROM password_reset_codes WHERE email = :email"),
                {"email": normalized_email},
            )
            session.commit()
            raise InvalidResetCodeError(
                "Mã xác nhận đã bị hủy do nhập sai quá 5 lần. Vui lòng yêu cầu mã mới."
            )

        session.execute(
            text(
                """
                UPDATE password_reset_codes
                SET failed_attempts = :attempts
                WHERE email = :email
                """
            ),
            {"attempts": next_attempts, "email": normalized_email},
        )
        session.commit()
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
