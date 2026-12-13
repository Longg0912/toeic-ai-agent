"""Password reset business logic with HMAC-SHA256 OTP, atomic lockout, and env-only secret."""

from __future__ import annotations

import hashlib
import hmac
import os
import secrets
import time
from pathlib import Path

from dotenv import load_dotenv
from sqlalchemy import text
from sqlalchemy.orm import Session

from backend.app.security.password import hash_password
from backend.app.services.registration import find_user_by_email

RESET_CODE_TTL_SECONDS = 15 * 60  # 15 minutes
MAX_RESET_VERIFY_ATTEMPTS = 5
MIN_HMAC_SECRET_LENGTH = 16

PROJECT_ROOT = Path(__file__).resolve().parents[3]
ENV_FILE = PROJECT_ROOT / ".env"


class InvalidResetCodeError(Exception):
    """Raised when a password reset code is invalid, expired, or locked out."""


class ResetConfigurationError(RuntimeError):
    """Raised when no cryptographic secret is configured for OTP HMAC hashing."""


def _otp_hmac_key() -> bytes:
    """Load HMAC key strictly from environment/.env without any hardcoded fallback."""
    load_dotenv(dotenv_path=ENV_FILE, override=False)
    secret = (
        os.getenv("OTP_HMAC_SECRET", "").strip()
        or os.getenv("JWT_SECRET_KEY", "").strip()
    )
    if len(secret) < MIN_HMAC_SECRET_LENGTH:
        raise ResetConfigurationError(
            "Password reset secret is not configured. "
            "Set OTP_HMAC_SECRET or JWT_SECRET_KEY (min 16 characters)."
        )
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
    # Validate cryptographic configuration up front regardless of email existence.
    _otp_hmac_key()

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
    """Verify the hashed reset code with atomic attempt lockout and update password."""
    normalized_email = email.strip().lower()
    candidate_hash = hash_reset_code(normalized_email, reset_code)
    _ensure_reset_table(session)

    row = session.execute(
        text(
            """
            SELECT code_hash, expires_at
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
    if not hmac.compare_digest(stored_hash, candidate_hash):
        # Atomic SQL increment + conditional purge prevents parallel race conditions
        session.execute(
            text(
                """
                UPDATE password_reset_codes
                SET failed_attempts = failed_attempts + 1
                WHERE email = :email
                """
            ),
            {"email": normalized_email},
        )
        purged = session.execute(
            text(
                """
                DELETE FROM password_reset_codes
                WHERE email = :email
                  AND failed_attempts >= :max_attempts
                """
            ),
            {
                "email": normalized_email,
                "max_attempts": MAX_RESET_VERIFY_ATTEMPTS,
            },
        )
        session.commit()

        if purged.rowcount and purged.rowcount > 0:
            raise InvalidResetCodeError(
                "Mã xác nhận đã bị hủy do nhập sai quá 5 lần. Vui lòng yêu cầu mã mới."
            )
        raise InvalidResetCodeError("Mã xác nhận không hợp lệ hoặc đã hết hạn.")

    # Consume the valid OTP atomically so concurrent reset calls cannot reuse it
    consumed = session.execute(
        text(
            """
            DELETE FROM password_reset_codes
            WHERE email = :email
              AND code_hash = :code_hash
              AND expires_at > :now
            """
        ),
        {
            "email": normalized_email,
            "code_hash": candidate_hash,
            "now": current_time,
        },
    )
    if consumed.rowcount != 1:
        session.rollback()
        raise InvalidResetCodeError("Mã xác nhận không hợp lệ hoặc đã hết hạn.")

    user = find_user_by_email(session, normalized_email)
    if user is None or not user.is_active:
        session.commit()
        raise InvalidResetCodeError("Tài khoản không hợp lệ.")

    user.password_hash = hash_password(new_password)

    try:
        session.commit()
    except Exception:
        session.rollback()
        raise
