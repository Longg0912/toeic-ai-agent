"""Secure CLI script to create or promote an administrator account.

Usage (interactive - recommended):
    python scripts/create_admin.py

Usage (non-interactive via environment variables):
    $env:ADMIN_EMAIL="admin@example.com"
    $env:ADMIN_PASSWORD="YourStrongPassword123!"
    python scripts/create_admin.py
"""

from __future__ import annotations

import getpass
import os
import re
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from backend.app.db.models import User  # noqa: E402
from backend.app.db.session import SessionLocal  # noqa: E402
from backend.app.security.password import hash_password  # noqa: E402

EMAIL_PATTERN = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
MIN_PASSWORD_LENGTH = 12


def upsert_admin_user(
    *,
    email: str,
    password: str,
    session_factory=SessionLocal,
) -> tuple[User, bool]:
    """Create a new admin user or promote/reset an existing user cleanly.

    Returns (user, created_flag).
    """
    cleaned_email = email.strip().lower()
    if not EMAIL_PATTERN.match(cleaned_email):
        raise ValueError("Email không hợp lệ (ví dụ: admin@example.com).")

    if not MIN_PASSWORD_LENGTH <= len(password) <= 128:
        raise ValueError(
            f"Mật khẩu phải có từ {MIN_PASSWORD_LENGTH} đến 128 ký tự."
        )

    db = session_factory()
    try:
        user = db.query(User).filter(User.email == cleaned_email).first()
        created = user is None
        if user is None:
            user = User(
                email=cleaned_email,
                password_hash=hash_password(password),
                role="admin",
                is_active=True,
            )
            db.add(user)
        else:
            user.role = "admin"
            user.is_active = True
            user.password_hash = hash_password(password)

        db.commit()
        db.refresh(user)
        return user, created
    finally:
        db.close()


def main() -> int:
    email = os.getenv("ADMIN_EMAIL", "").strip()
    password = os.getenv("ADMIN_PASSWORD", "")

    if not email:
        email = input("Nhập email tài khoản quản trị (ví dụ admin@example.com): ").strip()

    if not password:
        password = getpass.getpass("Nhập mật khẩu (tối thiểu 12 ký tự): ")
        confirm = getpass.getpass("Xác nhận lại mật khẩu: ")
        if password != confirm:
            print("Lỗi: Mật khẩu xác nhận không khớp.", file=sys.stderr)
            return 1

    try:
        user, created = upsert_admin_user(email=email, password=password)
    except ValueError as exc:
        print(f"Lỗi: {exc}", file=sys.stderr)
        return 1

    action_text = "Đã tạo mới" if created else "Đã cập nhật quyền & mật khẩu"
    print(f"{action_text} tài khoản quản trị: {user.email} (role={user.role})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
