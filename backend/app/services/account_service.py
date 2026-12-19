"""Account settings, quota telemetry, and authenticated password change."""

from __future__ import annotations

import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from backend.app.db.models import Document, StudentProfile, User
from backend.app.security.password import hash_password, verify_password

PROJECT_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_DATA_ROOT = PROJECT_ROOT / "data"
MAX_READING_SCORE = 495


class AccountError(Exception):
    """Base error for account management operations."""


class AccountValidationError(AccountError):
    """Raised when profile settings or password input is invalid."""


class InvalidCurrentPasswordError(AccountError):
    """Raised when the provided current password does not match."""


def _env_int(name: str, default: int) -> int:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        val = int(raw)
        return val if val > 0 else default
    except ValueError:
        return default


def _get_daily_ai_usage(db: Session, *, user_id: int) -> tuple[int, int]:
    daily_limit = _env_int("GEMINI_DAILY_QUOTA_PER_USER", 100)
    cols = db.execute(text("PRAGMA table_info(ai_daily_usage)")).fetchall()
    if not cols:
        return 0, daily_limit

    today_utc = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    row = db.execute(
        text(
            """
            SELECT request_count
            FROM ai_daily_usage
            WHERE user_id = :user_id AND usage_date = :usage_date
            """
        ),
        {"user_id": user_id, "usage_date": today_utc},
    ).fetchone()
    used = int(row[0]) if row and row[0] is not None else 0
    return used, daily_limit


def _get_personal_storage_usage(
    db: Session,
    *,
    user_id: int,
    data_root: Path | None = None,
) -> dict[str, int]:
    max_docs = _env_int("MAX_PERSONAL_DOCUMENTS_PER_USER", 20)
    max_bytes = _env_int("MAX_PERSONAL_STORAGE_BYTES_PER_USER", 50 * 1024 * 1024)
    root = (data_root or DEFAULT_DATA_ROOT).resolve()

    docs = db.scalars(
        select(Document).where(Document.owner_user_id == user_id)
    ).all()

    used_bytes = 0
    for doc in docs:
        try:
            p = (root / Path(doc.storage_path)).resolve()
            if p.is_relative_to(root) and p.is_file():
                used_bytes += p.stat().st_size
        except OSError:
            continue

    return {
        "personal_docs_count": len(docs),
        "personal_docs_max": max_docs,
        "personal_storage_used_bytes": used_bytes,
        "personal_storage_max_bytes": max_bytes,
    }


def get_account_settings(
    db: Session,
    *,
    user: User,
    data_root: Path | None = None,
) -> dict[str, Any]:
    """Return profile preferences and current AI / Personal RAG quota usage."""
    profile = db.get(StudentProfile, user.id)
    ai_used, ai_limit = _get_daily_ai_usage(db, user_id=user.id)
    storage = _get_personal_storage_usage(db, user_id=user.id, data_root=data_root)

    return {
        "user_id": user.id,
        "email": user.email,
        "role": user.role,
        "target_score": profile.target_score if profile is not None else None,
        "timezone": profile.timezone if profile is not None else "Asia/Ho_Chi_Minh",
        "ai_quota_used_today": ai_used,
        "ai_quota_daily_limit": ai_limit,
        **storage,
    }


def update_account_settings(
    db: Session,
    *,
    user: User,
    target_score: int | None = None,
    update_target_score: bool = False,
    tz_name: str | None = None,
    data_root: Path | None = None,
) -> dict[str, Any]:
    """Create or update the user's TOEIC Reading target score (0-495) and timezone."""
    if update_target_score and target_score is not None:
        if (
            isinstance(target_score, bool)
            or not isinstance(target_score, int)
            or not 0 <= target_score <= MAX_READING_SCORE
        ):
            raise AccountValidationError(
                f"Điểm mục tiêu TOEIC Reading phải là số nguyên từ 0 đến {MAX_READING_SCORE}."
            )

    clean_tz: str | None = None
    if tz_name is not None:
        clean_tz = tz_name.strip()
        if not clean_tz or len(clean_tz) > 64:
            raise AccountValidationError("Múi giờ không hợp lệ.")
        try:
            ZoneInfo(clean_tz)
        except ZoneInfoNotFoundError:
            raise AccountValidationError(
                f"Múi giờ '{clean_tz}' không được hỗ trợ (ví dụ: Asia/Ho_Chi_Minh, UTC)."
            ) from None

    profile = db.get(StudentProfile, user.id)
    if profile is None:
        profile = StudentProfile(
            user_id=user.id,
            target_score=target_score if update_target_score else None,
            timezone=clean_tz or "Asia/Ho_Chi_Minh",
        )
        db.add(profile)
    else:
        if update_target_score:
            profile.target_score = target_score
        if clean_tz is not None:
            profile.timezone = clean_tz

    db.commit()
    db.refresh(profile)
    return get_account_settings(db, user=user, data_root=data_root)


def change_user_password(
    db: Session,
    *,
    user: User,
    current_password: str,
    new_password: str,
) -> None:
    """Verify current password and update the user's Argon2id password hash."""
    if not current_password or not verify_password(current_password, user.password_hash):
        raise InvalidCurrentPasswordError("Mật khẩu hiện tại không chính xác.")

    if len(new_password) < 12 or len(new_password) > 128:
        raise AccountValidationError("Mật khẩu mới phải có từ 12 đến 128 ký tự.")

    if current_password == new_password:
        raise AccountValidationError("Mật khẩu mới phải khác mật khẩu hiện tại.")

    user.password_hash = hash_password(new_password)
    db.commit()
