"""Password reset business logic with short-lived verification codes."""

from __future__ import annotations

import hmac
import secrets
import time
from dataclasses import dataclass

from sqlalchemy.orm import Session

from backend.app.security.password import hash_password
from backend.app.services.registration import find_user_by_email

RESET_CODE_TTL_SECONDS = 15 * 60  # 15 minutes


class InvalidResetCodeError(Exception):
    """Raised when a password reset code is invalid or expired."""


@dataclass(frozen=True)
class _ResetEntry:
    code: str
    expires_at: float


# In-memory store keyed by normalized email.
_RESET_STORE: dict[str, _ResetEntry] = {}


def clear_reset_codes() -> None:
    """Clear all pending reset codes (helper for tests)."""
    _RESET_STORE.clear()


def create_password_reset_code(
    session: Session,
    *,
    email: str,
    now: float | None = None,
) -> str | None:
    """Create a 6-digit reset code for an active user.

    Returns the 6-digit code if the account exists and is active,
    otherwise returns None without revealing account existence.
    """
    normalized_email = email.strip().lower()
    user = find_user_by_email(session, normalized_email)

    if user is None or not user.is_active:
        return None

    code = f"{secrets.randbelow(1_000_000):06d}"
    current_time = time.time() if now is None else now
    _RESET_STORE[normalized_email] = _ResetEntry(
        code=code,
        expires_at=current_time + RESET_CODE_TTL_SECONDS,
    )
    return code


def reset_user_password(
    session: Session,
    *,
    email: str,
    reset_code: str,
    new_password: str,
    now: float | None = None,
) -> None:
    """Verify the reset code and update the user's Argon2id password hash."""
    normalized_email = email.strip().lower()
    entry = _RESET_STORE.get(normalized_email)
    current_time = time.time() if now is None else now

    if entry is None or current_time >= entry.expires_at:
        _RESET_STORE.pop(normalized_email, None)
        raise InvalidResetCodeError("Mã xác nhận không hợp lệ hoặc đã hết hạn.")

    if not hmac.compare_digest(entry.code, reset_code.strip()):
        raise InvalidResetCodeError("Mã xác nhận không hợp lệ hoặc đã hết hạn.")

    user = find_user_by_email(session, normalized_email)
    if user is None or not user.is_active:
        _RESET_STORE.pop(normalized_email, None)
        raise InvalidResetCodeError("Tài khoản không hợp lệ.")

    user.password_hash = hash_password(new_password)

    try:
        session.commit()
    except Exception:
        session.rollback()
        raise

    _RESET_STORE.pop(normalized_email, None)
