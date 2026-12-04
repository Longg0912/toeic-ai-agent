"""Tests for POST /auth/forgot-password and POST /auth/reset-password with email delivery."""

from unittest.mock import patch

from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend.app.api.deps import get_db
from backend.app.db.base import Base
import backend.app.db.models  # noqa: F401
from backend.app.main import app
from backend.app.services.password_reset import clear_reset_codes


def _make_client():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )

    @event.listens_for(engine, "connect")
    def _set_sqlite_pragma(dbapi_connection, _connection_record):
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    Base.metadata.create_all(engine)
    TestingSessionLocal = sessionmaker(bind=engine)

    def override_get_db():
        db = TestingSessionLocal()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_get_db
    clear_reset_codes()
    return TestClient(app)


def test_forgot_and_reset_password_sends_code_via_email():
    client = _make_client()
    sent_emails: list[dict[str, str]] = []

    def fake_send_email(*, to_email: str, reset_code: str) -> None:
        sent_emails.append({"to_email": to_email, "reset_code": reset_code})

    try:
        email = "reset_student@example.com"
        old_password = "OldPassword@2026"
        new_password = "NewPassword@2026"

        reg = client.post(
            "/auth/register",
            json={"email": email, "password": old_password},
        )
        assert reg.status_code == 201

        with patch(
            "backend.app.api.routes.auth.send_password_reset_email",
            side_effect=fake_send_email,
        ):
            forgot = client.post(
                "/auth/forgot-password",
                json={"email": email},
            )

        assert forgot.status_code == 200
        # Security: reset_code must NEVER be exposed in the HTTP response.
        assert "reset_code" not in forgot.json()
        assert len(sent_emails) == 1
        assert sent_emails[0]["to_email"] == email

        code = sent_emails[0]["reset_code"]
        assert isinstance(code, str) and len(code) == 6

        # Wrong code fails
        bad = client.post(
            "/auth/reset-password",
            json={
                "email": email,
                "reset_code": "000000" if code != "000000" else "999999",
                "new_password": new_password,
            },
        )
        assert bad.status_code == 400

        # Valid code succeeds
        ok = client.post(
            "/auth/reset-password",
            json={
                "email": email,
                "reset_code": code,
                "new_password": new_password,
            },
        )
        assert ok.status_code == 200

        # Old password no longer works
        old_login = client.post(
            "/auth/login",
            json={"email": email, "password": old_password},
        )
        assert old_login.status_code == 401

        # New password works
        new_login = client.post(
            "/auth/login",
            json={"email": email, "password": new_password},
        )
        assert new_login.status_code == 200
        assert "access_token" in new_login.json()
    finally:
        app.dependency_overrides.clear()
        clear_reset_codes()
